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

test('a changed selection creates the replacement before removing the old hook and delete clears its state', async () => {
  const client = fakeClient();
  const state: Subscription = {};
  const url = 'https://workflow.example/callback?existing=yes';
  assert.equal(await checkSubscription(client, state, url, ['a']), false);
  await createSubscription(client, state, url, ['a', 'b'], 'Local');
  assert.equal(state.registrations![url].hookId, 14);
  assert.equal(state.registrations![url].secret, 'fixture-key');
  assert.ok(state.registrations![url].registration);
  const callback = new URL(client.calls[0]);
  assert.equal(callback.searchParams.get('existing'), 'yes');
  assert.equal(callback.searchParams.get('registration'), state.registrations![url].registration);
  assert.equal(await checkSubscription(client, state, url, ['b', 'a']), true);
  assert.equal(await checkSubscription(client, state, url, ['a', 'c']), false);
  client.hook.is_enabled = false;
  assert.equal(await checkSubscription(client, state, url, ['a', 'b']), false);
  await createSubscription(client, state, url, ['a', 'b'], 'Local');
  assert.equal(client.calls[2], 'delete 14');
  assert.notEqual(new URL(client.calls[1]).searchParams.get('registration'), callback.searchParams.get('registration'));
  await deleteSubscription(async () => client, state, url);
  await deleteSubscription(async () => client, state, url);
  assert.deepEqual(state.registrations, {});
  assert.deepEqual(state.retired, [callback.searchParams.get('registration'), new URL(client.calls[1]).searchParams.get('registration')]);
  assert.equal(client.calls.at(-1), 'delete 14');
  assert.equal(client.calls.length, 4);
});

test('lookup and create failures preserve the entry, and failed teardown retires it', async () => {
  const client = fakeClient();
  const url = 'https://workflow.example';
  const entry = { apiRoot: client.apiRoot, hookId: 14, secret: 'fixture-key', registration: 'current' };
  const state: Subscription = { registrations: { [url]: entry } };
  client.getHook = async () => { throw new OdinError(404, 'Hook not found.'); };
  assert.equal(await checkSubscription(client, state, url, ['a']), false);
  client.getHook = async () => { throw new OdinError(403, 'Access denied.'); };
  await assert.rejects(checkSubscription(client, state, url, ['a']), { status: 403 });
  client.createHook = async () => { throw new OdinError(503, 'Try again later.'); };
  await assert.rejects(createSubscription(client, state, url, ['a', 'b'], 'Local'), { status: 503 });
  assert.deepEqual(state, { registrations: { [url]: entry } });
  assert.deepEqual(client.calls, []);
  client.deleteHook = async () => { throw new Error('Offline'); };
  await assert.rejects(deleteSubscription(async () => client, state, url), /hook 14 at https:\/\/odin.example/);
  assert.deepEqual(state, { registrations: {}, retired: ['current'] });
});

test('changing the ODIN address never deletes a different subscription with the same id', async () => {
  const client = fakeClient();
  const old = fakeClient();
  old.apiRoot = 'https://previous.example/api';
  const url = 'https://workflow.example';
  const state: Subscription = { registrations: {
    [url]: { apiRoot: old.apiRoot, hookId: 14, secret: 'old', registration: 'old' },
  } };
  const before = structuredClone(state);
  assert.equal(await checkSubscription(client, state, url, ['a', 'b']), false);
  assert.deepEqual(state, before);
  const create = client.createHook;
  client.createHook = async () => { throw new OdinError(409, 'Hook limit reached.'); };
  await assert.rejects(createSubscription(client, state, url, ['a', 'b'], 'Local'), { status: 409 });
  assert.deepEqual(state, before);
  client.createHook = create;
  await createSubscription(client, state, url, ['a', 'b'], 'Local');
  assert.deepEqual(state.retired, ['old']);
  assert.deepEqual(old.calls, []);
  assert.equal(client.calls.length, 1);
  assert.equal(state.registrations![url].apiRoot, client.apiRoot);
  assert.notEqual(state.registrations![url].registration, 'old');
});

test('only a valid signed delivery to the active registration produces an item', () => {
  const url = 'https://workflow.example';
  const state: Subscription = { retired: ['retired'], registrations: {
    [url]: { apiRoot: 'https://odin.example/api', hookId: 14, secret: 'fixture-key', registration: 'current' },
  } };
  const raw = Buffer.from('{ "id": "occurrence", "job": null }');
  const now = 1760000000;
  function sign(raw: Buffer) {
    return 't=' + now + ',v1=' + createHmac('sha256', state.registrations![url].secret).update(now + '.').update(raw).digest('hex');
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
  assert.deepEqual(receiveDelivery({}, 'current', header, raw, now), { status: 503 });
  const invalid = Buffer.from('{');
  assert.deepEqual(receiveDelivery(state, 'current', sign(invalid), invalid, now), { status: 400 });
});

test('only the twenty most recently retired registrations can remove an ODIN hook', async () => {
  const client = fakeClient();
  const state: Subscription = {};
  const url = 'https://workflow.example';
  const retired = [];
  for (let i = 0; i < 22; i++) {
    await createSubscription(client, state, url, ['a', 'b'], 'Local');
    retired.push(state.registrations![url].registration);
    await deleteSubscription(async () => client, state, url);
  }
  assert.deepEqual(state.retired, retired.slice(-20));
  assert.equal(receiveDelivery(state, retired[1], undefined, undefined, 0).status, 503);
  assert.equal(receiveDelivery(state, retired[2], undefined, undefined, 0).status, 410);
});

test('create keeps only the newest callback for the other mode and retires older entries', async () => {
  const client = fakeClient();
  const url = 'https://workflow.example/';
  const testHook = { apiRoot: client.apiRoot, secret: 'fixture', isTest: true };
  const older = { ...testHook, hookId: 1, registration: 'older' };
  const newer = { ...testHook, hookId: 2, registration: 'newer' };
  const state: Subscription = { registrations: { [url + 'one']: older, [url + 'two']: newer } };
  await createSubscription(client, state, url, ['a', 'b'], 'Local');
  assert.deepEqual(Object.keys(state.registrations!), [url + 'two', url]);
  assert.deepEqual(state.registrations![url + 'two'], newer);
  assert.equal(state.registrations![url].hookId, client.hook.id);
  assert.deepEqual(client.calls.slice(1), ['delete 1']);
  assert.deepEqual(state.retired, ['older']);
});

test('every obsolete registration is retired before the first cleanup request', async () => {
  const client = fakeClient();
  const url = 'https://workflow.example/';
  const hook = { apiRoot: client.apiRoot, secret: 'fixture' };
  const state: Subscription = { registrations: {
    'https://moved.example/one': { ...hook, hookId: 1, registration: 'one' },
    'https://moved.example/two': { ...hook, hookId: 2, registration: 'two' },
  } };
  let seen: number[] = [];
  client.deleteHook = async () => { seen.push(receiveDelivery(state, 'two', undefined, undefined, 0).status); };
  await createSubscription(client, state, url, ['a', 'b'], 'Local');
  assert.deepEqual(seen, [410, 410]);
  assert.deepEqual(state.retired, ['one', 'two']);
});

test('reactivating a legacy registration retires its id and preserves the other registration', async () => {
  const client = fakeClient();
  const entry = { apiRoot: client.apiRoot, hookId: 14, secret: 'fixture', registration: 'old' };
  const testSubscription = { ...entry, hookId: 15, registration: 'other' };
  const state: Subscription = { subscription: entry, testSubscription };
  const url = 'https://workflow.example';
  assert.equal(await checkSubscription(client, state, url, ['a', 'b']), false);
  await createSubscription(client, state, url, ['a', 'b'], 'Local');
  assert.equal(client.calls[1], 'delete 14');
  assert.equal(state.subscription, undefined);
  assert.deepEqual(state.testSubscription, testSubscription);
  assert.deepEqual(state.retired, ['old']);
});
