import { randomUUID } from 'node:crypto';
import { OdinError, toItem, verifySignature } from './odin.ts';
import type { OdinClient, Payload } from './odin.ts';

type Client = Pick<OdinClient, 'apiRoot' | 'events' | 'createHook' | 'getHook' | 'atRoot'>;
type HookRef = { apiRoot: string; hookId: number };
type Registration = HookRef & { secret: string; registration: string; isTest?: boolean };
export type Subscription = {
  registrations?: Record<string, Registration>;
  retired?: string[];
  pendingCleanup?: HookRef[];
  // Earlier versions stored registrations without their callback URLs.
  subscription?: Registration;
  testSubscription?: Registration;
};

export async function eventOptions(client: Pick<Client, 'events'>) {
  return (await client.events()).map(({ label, event }) => ({ name: label, value: event }));
}

function cleanupError(entries: HookRef[]) {
  const hooks = entries.map(entry => `hook ${entry.hookId} at ${entry.apiRoot}`).join(', ');
  return new Error(`Could not remove ODIN ${hooks}. Delete this hook in ODIN under Settings, Automation hooks.`);
}

async function removeHook(client: Client, entry: HookRef) {
  await client.atRoot(entry.apiRoot).deleteHook(entry.hookId);
}

async function retryCleanup(client: Client, state: Subscription) {
  if (!state.pendingCleanup?.length) return;
  for (const entry of state.pendingCleanup) {
    try {
      await removeHook(client, entry);
      state.pendingCleanup = state.pendingCleanup.filter(ref => ref.apiRoot !== entry.apiRoot || ref.hookId !== entry.hookId);
    } catch {
      // Keep the farm and id for the next lifecycle call.
    }
  }
}

function retire(state: Subscription, entry: Registration) {
  state.retired = [...(state.retired ?? []), entry.registration].slice(-20);
}

export async function deleteSubscription(getClient: () => Promise<Client>, state: Subscription, url: string) {
  const entry = state.registrations?.[url];
  const pending = state.pendingCleanup ?? [];
  if (!entry && !pending.length) {
    // The previous format did not record which URL teardown belongs to.
    const legacy = [state.subscription, state.testSubscription].filter((hook): hook is Registration => hook?.hookId !== undefined);
    if (legacy.length) throw cleanupError(legacy);
    return true;
  }
  let client: Client;
  try {
    client = await getClient();
  } catch {
    throw cleanupError(entry ? [entry, ...pending] : pending);
  }
  await retryCleanup(client, state);
  if (entry) {
    try {
      await removeHook(client, entry);
    } catch {
      throw cleanupError([entry, ...(state.pendingCleanup ?? [])]);
    }
    retire(state, entry);
    delete state.registrations![url];
  }
  if (state.pendingCleanup?.length) throw cleanupError(state.pendingCleanup);
  return true;
}

export async function checkSubscription(client: Client, state: Subscription, url: string, events: string[]) {
  await retryCleanup(client, state);
  const entry = state.registrations?.[url];
  if (!entry || entry.apiRoot !== client.apiRoot || !entry.secret || !entry.registration) return false;
  try {
    const hook = await client.getHook(entry.hookId);
    const selected = new Set(events);
    return hook.is_enabled && hook.events.length === selected.size && hook.events.every(event => selected.has(event));
  } catch (error) {
    if (error instanceof OdinError && error.status === 404) return false;
    throw error;
  }
}

export async function createSubscription(client: Client, state: Subscription, webhookUrl: string, events: string[], name?: string, isTest = false) {
  const target = new URL(webhookUrl);
  const registration = randomUUID();
  target.searchParams.set('registration', registration);
  await retryCleanup(client, state);

  const createHook = () => client.createHook(target.href, events, name);
  let hook: Awaited<ReturnType<typeof createHook>> | undefined;

  async function replace(entry: Registration) {
    try {
      await removeHook(client, entry);
    } catch {
      // If neither operation succeeds, the old registration is still active.
      hook ??= await createHook();
      state.pendingCleanup = [...(state.pendingCleanup ?? []), { apiRoot: entry.apiRoot, hookId: entry.hookId }];
    }
    retire(state, entry);
  }

  state.registrations ??= {};
  const registrations = state.registrations;
  // Test and production can coexist on this instance. The creation mode only
  // identifies an obsolete address when n8n supplies a new URL for that kind.
  const testCallback = registrations[webhookUrl]?.isTest ?? isTest;
  for (const [url, entry] of Object.entries(registrations)) {
    if (url === webhookUrl || Boolean(entry.isTest) === testCallback || new URL(url).origin !== target.origin) {
      await replace(entry);
      delete registrations[url];
    }
  }
  const legacyKey = testCallback ? 'testSubscription' : 'subscription';
  const legacy = state[legacyKey];
  if (legacy?.hookId !== undefined) await replace(legacy);
  delete state[legacyKey];

  hook ??= await createHook();
  registrations[webhookUrl] = { apiRoot: client.apiRoot, hookId: hook.id, secret: hook.secret, registration, isTest: testCallback };
  return true;
}

export async function rawDeliveryBody(request: { body: unknown; rawBody?: unknown; readRawBody?: () => Promise<unknown> }) {
  await request.readRawBody?.();
  return request.rawBody ?? request.body;
}

export function receiveDelivery(state: Subscription, url: string, registration: unknown, header: unknown,
  raw: unknown, nowSeconds: number, legacyTest = false) {
  if (typeof registration !== 'string' || !registration) return { status: 401 } as const;
  const entry = state.registrations?.[url] ?? (legacyTest ? state.testSubscription : state.subscription);
  if (entry?.registration !== registration || entry.hookId === undefined) {
    return { status: state.retired?.includes(registration) ? 410 : 503 } as const;
  }
  if (!(Buffer.isBuffer(raw) || raw instanceof Uint8Array) || !verifySignature(entry.secret, header, raw, nowSeconds)) {
    return { status: 401 } as const;
  }
  let payload: Payload;
  try {
    payload = JSON.parse(Buffer.from(raw).toString('utf8'));
  } catch {
    return { status: 400 } as const;
  }
  if (!payload || typeof payload !== 'object' || Array.isArray(payload)) return { status: 400 } as const;
  return { status: 200, item: toItem(payload) } as const;
}
