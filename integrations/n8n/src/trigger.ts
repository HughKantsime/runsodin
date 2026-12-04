import { randomUUID } from 'node:crypto';
import { OdinError, toItem, verifySignature } from './odin.ts';
import type { OdinClient, Payload } from './odin.ts';

type Client = Pick<OdinClient, 'apiRoot' | 'events' | 'createHook' | 'getHook' | 'deleteHook'>;
type HookRef = { apiRoot: string; hookId: number };
type Registration = HookRef & { secret: string; registration: string; isTest?: boolean };
export type Subscription = {
  registrations?: Record<string, Registration>;
  retired?: string[];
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

function markRetired(state: Subscription, entry: Registration) {
  if (state.retired?.includes(entry.registration)) return;
  state.retired = [...(state.retired ?? []), entry.registration].slice(-20);
}

async function retire(client: Client | undefined, state: Subscription, entry: Registration, reportFailure = false) {
  markRetired(state, entry);
  if (!client || entry.apiRoot !== client.apiRoot) return;
  try {
    await client.deleteHook(entry.hookId);
  } catch {
    if (reportFailure) throw cleanupError([entry]);
  }
}

export async function deleteSubscription(getClient: () => Promise<Client>, state: Subscription, url: string) {
  const registrations = state.registrations ?? {};
  const entry = registrations[url];
  const entries = entry ? [[url, entry] as const] : Object.entries(registrations);
  if (!entries.length) {
    const legacy = [state.subscription, state.testSubscription].filter((hook): hook is Registration => hook?.hookId !== undefined);
    if (legacy.length) throw cleanupError(legacy);
    return true;
  }
  let client: Client | undefined;
  try {
    client = await getClient();
  } catch {
    if (entry) throw cleanupError([entry]);
  }
  for (const [callback, hook] of entries) {
    delete registrations[callback];
    await retire(client, state, hook, Boolean(entry));
  }
  return true;
}

export async function checkSubscription(client: Client, state: Subscription, url: string, events: string[]) {
  const entry = state.registrations?.[url];
  if (!entry) return false;
  // Another farm's registration stays active until create has made its replacement.
  if (entry.apiRoot !== client.apiRoot) return false;
  if (!entry.secret || !entry.registration) return false;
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
  const hook = await client.createHook(target.href, events, name);
  state.registrations ??= {};
  const registrations = state.registrations;
  const testCallback = registrations[webhookUrl]?.isTest ?? isTest;
  const previous = Object.entries(registrations);
  // Keep at most the newest callback for the other mode on this instance and farm.
  const keep = previous.filter(([url, entry]) => url !== webhookUrl && entry.apiRoot === client.apiRoot
    && Boolean(entry.isTest) !== testCallback && new URL(url).origin === target.origin).at(-1);
  const obsolete: Registration[] = [];
  for (const [url, entry] of previous) {
    if (url === keep?.[0]) continue;
    delete registrations[url];
    obsolete.push(entry);
  }
  const legacyKey = testCallback ? 'testSubscription' : 'subscription';
  if (state[legacyKey]?.hookId !== undefined) obsolete.push(state[legacyKey]);
  delete state[legacyKey];
  registrations[webhookUrl] = { apiRoot: client.apiRoot, hookId: hook.id, secret: hook.secret, registration, isTest: testCallback };
  // Mark all first: a delivery for an old hook during the cleanup below is answered 410, not 503.
  for (const entry of obsolete) markRetired(state, entry);
  for (const entry of obsolete) await retire(client, state, entry);
  return true;
}

export async function rawDeliveryBody(request: { body: unknown; rawBody?: unknown; readRawBody?: () => Promise<unknown> }) {
  await request.readRawBody?.();
  return request.rawBody ?? request.body;
}

export function receiveDelivery(state: Subscription, registration: unknown, header: unknown,
  raw: unknown, nowSeconds: number) {
  if (typeof registration !== 'string' || !registration) return { status: 401 } as const;
  const entry = [...Object.values(state.registrations ?? {}), state.subscription, state.testSubscription]
    .find(hook => hook?.registration === registration);
  if (!entry || entry.hookId === undefined) {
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
