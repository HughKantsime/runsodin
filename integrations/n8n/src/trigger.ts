import { randomUUID } from 'node:crypto';
import { OdinError, toItem, verifySignature } from './odin.ts';
import type { OdinClient, Payload } from './odin.ts';

type Client = Pick<OdinClient, 'apiRoot' | 'events' | 'createHook' | 'getHook' | 'deleteHook'>;
export type Subscription = { apiRoot?: string; hookId?: number; secret?: string; registration?: string };

export async function eventOptions(client: Pick<Client, 'events'>) {
  return (await client.events()).map(({ label, event }) => ({ name: label, value: event }));
}

export async function deleteSubscription(client: Client, state: Subscription) {
  // After a credential change, the same numeric id can belong to another farm.
  if (state.apiRoot === client.apiRoot && state.hookId !== undefined) await client.deleteHook(state.hookId);
  delete state.apiRoot;
  delete state.hookId;
  delete state.secret;
  delete state.registration;
  return true;
}

export async function checkSubscription(client: Client, state: Subscription, events: string[]) {
  if (state.apiRoot !== client.apiRoot || state.hookId === undefined || !state.secret || !state.registration) return false;
  try {
    const hook = await client.getHook(state.hookId);
    const selected = new Set(events);
    return hook.is_enabled && hook.events.length === selected.size && hook.events.every(event => selected.has(event));
  } catch (error) {
    if (error instanceof OdinError && error.status === 404) return false;
    throw error;
  }
}

export async function createSubscription(client: Client, state: Subscription, webhookUrl: string, events: string[], name?: string) {
  const target = new URL(webhookUrl);
  // ODIN assigns its hook id after registration and never sends it to the callback.
  const registration = randomUUID();
  target.searchParams.set('registration', registration);
  await deleteSubscription(client, state);
  const hook = await client.createHook(target.href, events, name);
  Object.assign(state, { apiRoot: client.apiRoot, hookId: hook.id, secret: hook.secret, registration });
  return true;
}

export async function rawDeliveryBody(request: { body: unknown; rawBody?: unknown; readRawBody?: () => Promise<unknown> }) {
  await request.readRawBody?.();
  return request.rawBody ?? request.body;
}

export function receiveDelivery(state: Subscription, registration: unknown, header: unknown, raw: unknown, nowSeconds: number) {
  if (typeof registration !== 'string' || !registration) return { status: 401 } as const;
  if (registration !== state.registration || state.hookId === undefined) return { status: 410 } as const;
  if (!(Buffer.isBuffer(raw) || raw instanceof Uint8Array) || !state.secret || !verifySignature(state.secret, header, raw, nowSeconds)) {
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
