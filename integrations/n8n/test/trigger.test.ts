import assert from 'node:assert/strict';
import { createHmac } from 'node:crypto';
import { test } from 'node:test';
import { OdinError } from '../src/odin.ts';
import { checkSubscription, createSubscription, deleteSubscription, eventOptions, receiveDelivery } from '../src/trigger.ts';
import type { Subscription } from '../src/trigger.ts';

function fakeClient() {
  const hook = { id: 14, secret: 'fixture-key', events: ['a', 'b'], name: 'Local', is_enabled: true };
  const calls: string[] = [];
  return {
    apiRoot: 'https://odin.example/api',
    hook, calls,
    async events() { return [{ event: 'added_later', label: 'Added later', sample: {} }]; },
    async getHook(id: number) { assert.equal(id, hook.id); return hook; },
    async createHook(url: string, events: string[], name?: string) {
      assert.deepEqual(events, hook.events);
      assert.equal(name, hook.name);
      calls.push(url);
      return hook;
    },
    async deleteHook(id: number) { calls.push('delete ' + id); },
  };
}

test('options use the live event codes and labels', async () => {
  assert.deepEqual(await eventOptions(fakeClient()), [{ name: 'Added later', value: 'added_later' }]);
});

test('a changed selection replaces the old hook first and delete clears its state', async () => {
  const client = fakeClient();
  const state: Subscription = {};
  const url = 'https://workflow.example/callback?existing=yes';
  assert.equal(await checkSubscription(client, state, ['a']), false);
  await createSubscription(client, state, url, ['a', 'b'], 'Local');
  assert.equal(state.hookId, 14);
  assert.equal(state.secret, 'fixture-key');
  assert.ok(state.registration);
  const callback = new URL(client.calls[0]);
  assert.equal(callback.searchParams.get('existing'), 'yes');
  assert.equal(callback.searchParams.get('registration'), state.registration);
  assert.equal(await checkSubscription(client, state, ['b', 'a']), true);
  assert.equal(await checkSubscription(client, state, ['a', 'c']), false);
  client.hook.is_enabled = false;
  assert.equal(await checkSubscription(client, state, ['a', 'b']), false);
  await createSubscription(client, state, url, ['a', 'b'], 'Local');
  assert.equal(client.calls[1], 'delete 14');
  assert.notEqual(new URL(client.calls[2]).searchParams.get('registration'), callback.searchParams.get('registration'));
  await deleteSubscription(client, state);
  await deleteSubscription(client, state);
  assert.deepEqual(state, {});
  assert.equal(client.calls.at(-1), 'delete 14');
  assert.equal(client.calls.length, 4);
});

test('a missing hook can be replaced, while lookup or cleanup failures preserve the retry state', async () => {
  const client = fakeClient();
  const state = { apiRoot: client.apiRoot, hookId: 14, secret: 'fixture-key', registration: 'current' };
  client.getHook = async () => { throw new OdinError(404, 'Hook not found.'); };
  assert.equal(await checkSubscription(client, state, ['a']), false);
  client.getHook = async () => { throw new OdinError(403, 'Access denied.'); };
  await assert.rejects(checkSubscription(client, state, ['a']), { status: 403 });
  client.deleteHook = async () => { throw new OdinError(503, 'Try again later.'); };
  await assert.rejects(createSubscription(client, state, 'https://workflow.example', ['a', 'b'], 'Local'), { status: 503 });
  assert.deepEqual(state, { apiRoot: client.apiRoot, hookId: 14, secret: 'fixture-key', registration: 'current' });
  assert.deepEqual(client.calls, []);
});

test('changing the ODIN address never deletes a different subscription with the same id', async () => {
  const client = fakeClient();
  const state = { apiRoot: 'https://previous.example/api', hookId: 14, secret: 'old', registration: 'old' };
  assert.equal(await checkSubscription(client, state, ['a', 'b']), false);
  await createSubscription(client, state, 'https://workflow.example', ['a', 'b'], 'Local');
  assert.equal(client.calls.length, 1);
  assert.equal(state.apiRoot, client.apiRoot);
  assert.notEqual(state.registration, 'old');
});

test('only a valid signed delivery to the active registration produces an item', () => {
  const state = { hookId: 14, secret: 'fixture-key', registration: 'current' };
  const raw = Buffer.from('{ "id": "occurrence", "job": null }');
  const now = 1760000000;
  function sign(raw: Buffer) {
    return 't=' + now + ',v1=' + createHmac('sha256', state.secret).update(now + '.').update(raw).digest('hex');
  }
  const header = sign(raw);
  const delivery = receiveDelivery(state, 'current', header, raw, now);
  assert.equal(delivery.status, 200);
  assert.equal(delivery.item.id, 'occurrence');
  assert.equal(delivery.item.job_name, null);
  assert.deepEqual(receiveDelivery(state, 'current', header, Buffer.from(JSON.stringify(JSON.parse(raw.toString()))), now), { status: 401 });
  assert.deepEqual(receiveDelivery(state, 'current', header, JSON.parse(raw.toString()), now), { status: 401 });
  assert.deepEqual(receiveDelivery(state, 'current', undefined, raw, now), { status: 401 });
  assert.deepEqual(receiveDelivery(state, undefined, header, raw, now), { status: 401 });
  assert.deepEqual(receiveDelivery(state, 'retired', header, raw, now), { status: 410 });
  assert.deepEqual(receiveDelivery({}, 'current', header, raw, now), { status: 410 });
  const invalid = Buffer.from('{');
  assert.deepEqual(receiveDelivery(state, 'current', sign(invalid), invalid, now), { status: 400 });
});
