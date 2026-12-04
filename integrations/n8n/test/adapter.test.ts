import assert from 'node:assert/strict';
import { createHmac } from 'node:crypto';
import { readFileSync } from 'node:fs';
import { beforeEach, test } from 'node:test';
import { OdinTrigger } from '../nodes/OdinTrigger/OdinTrigger.node.ts';
import type { Subscription } from '../src/trigger.ts';
import { OdinApi } from '../credentials/OdinApi.credentials.ts';

beforeEach(t => {
  t.mock.method(globalThis, 'fetch', () => { throw new Error('Unexpected global fetch'); });
});

test('the configured event picker displays new ODIN events without a package update', async () => {
  const trigger = new OdinTrigger();
  const picker = trigger.description.properties.find(option => option.name === 'events');
  assert.equal(picker?.type, 'multiOptions');
  assert.equal(picker?.required, true);
  assert.equal(picker?.options, undefined);
  const loader = picker?.typeOptions?.loadOptionsMethod;
  assert.equal(typeof loader, 'string');
  const credential = new OdinApi();
  const options = await trigger.methods.loadOptions[loader].call({
    helpers: {
      async httpRequest(options) {
        assert.equal(options.url, 'https://odin.example/api/automation/events');
        assert.equal(new Headers(options.headers).get('X-API-Key'), 'tok-fix');
        return { statusCode: 200, body: [{ label: 'New on this installation', event: 'new_on_this_installation', sample: {} }] };
      },
    },
    async getCredentials(name: string) {
      assert.equal(name, credential.name);
      return { baseUrl: 'https://odin.example', apiToken: 'tok-fix' };
    },
  });
  assert.deepEqual(options, [{ name: 'New on this installation', value: 'new_on_this_installation' }]);
});

test('the webhook adapter sends HTTP responses and emits only authenticated raw bytes', async () => {
  const trigger = new OdinTrigger();
  const subscription = { registration: 'active', hookId: 5, secret: 'fixture' };
  const testSubscription = { registration: 'testing', hookId: 6, secret: 'fix-two' };
  const raw = Buffer.from('{ "id": "event" }');
  const now = Math.floor(Date.now() / 1000);
  const signature = (key: string) => 't=' + now + ',v1=' + createHmac('sha256', key).update(now + '.').update(raw).digest('hex');
  let callback = prod;
  let statusCode;
  let ended = false;
  const data = {
    registrations: { [prod]: subscription, [testing]: testSubscription },
    retired: ['retired'],
  };
  const request = {
    query: { registration: 'active' },
    headers: { 'x-odin-signature': signature(subscription.secret) },
    body: { id: 'event' }, rawBody: undefined as Buffer | undefined,
    async readRawBody() { this.rawBody = raw; },
  };
  const context = {
    getNodeWebhookUrl: () => callback,
    getMode: () => callback === testing ? 'manual' : 'webhook',
    getWorkflowStaticData: (scope: string) => {
      assert.equal(scope, 'node');
      return data;
    },
    getRequestObject: () => request,
    getResponseObject: () => ({
      status(status: number) { statusCode = status; return this; },
      end() { ended = true; },
    }),
  };
  const good = await trigger.webhook.call(context);
  assert.equal(ended, false);
  assert.equal(statusCode, undefined);
  assert.equal(good.noWebhookResponse, undefined);
  assert.equal(trigger.description.webhooks[0].responseMode, 'onReceived');
  assert.equal(good.workflowData?.[0][0].json.id, 'event');
  request.headers['x-odin-signature'] = 'invalid';
  assert.deepEqual(await trigger.webhook.call(context), { noWebhookResponse: true });
  assert.equal(statusCode, 401);
  assert.equal(ended, true);
  request.query.registration = 'retired';
  assert.deepEqual(await trigger.webhook.call(context), { noWebhookResponse: true });
  assert.equal(statusCode, 410);
  request.query.registration = 'unknown';
  assert.deepEqual(await trigger.webhook.call(context), { noWebhookResponse: true });
  assert.equal(statusCode, 503);
  request.query.registration = 'testing';
  request.headers['x-odin-signature'] = signature(subscription.secret);
  assert.deepEqual(await trigger.webhook.call(context), { noWebhookResponse: true });
  assert.equal(statusCode, 401);
  request.headers['x-odin-signature'] = signature(testSubscription.secret);
  assert.equal((await trigger.webhook.call(context)).workflowData?.[0][0].json.id, 'event');
  callback = testing;
  context.getResponseObject = () => { throw new Error('Response already owned by n8n'); };
  assert.equal((await trigger.webhook.call(context)).workflowData?.[0][0].json.id, 'event');
});

const prod = 'https://workflow.example/custom/live';
const testing = 'https://workflow.example/custom/test';
const farm = 'https://farm.example';
const otherFarm = 'https://other.example';

function lifecycle() {
  const hooks = new Map<string, { target_url: string; events: string[]; is_enabled: boolean }>();
  const calls: string[] = [];
  const data: Subscription = {};
  let id = 0;
  const fixture = {
    callback: prod, mode: 'webhook', farm, credentials: true, refuse: false, hookLimit: Infinity, calls, hooks, data,
  };
  const methods = new OdinTrigger().webhookMethods.default;
  const context = {
    getNodeWebhookUrl(name: string) { assert.equal(name, 'default'); return fixture.callback; },
    getMode: () => fixture.mode,
    getWorkflowStaticData: () => data,
    getNodeParameter: (name: string) => name === 'events' ? ['a'] : 'Local',
    async getCredentials() {
      if (!fixture.credentials) throw new Error('missing tok-fix');
      return { baseUrl: fixture.farm, apiToken: 'tok-fix' };
    },
    helpers: {
      async httpRequest(options) {
        const { method, url, body } = options;
        calls.push(method + ' ' + url);
        assert.equal(options.returnFullResponse, true);
        assert.equal(options.ignoreHttpStatusErrors, true);
        assert.equal(options.disableFollowRedirect, true);
        assert.equal(new Headers(options.headers).get('X-API-Key'), 'tok-fix');
        if (method === 'POST') {
          if (hooks.size >= fixture.hookLimit) {
            return { statusCode: 409, body: { detail: 'You already have 20 automation hooks here. Delete one to add another.' } };
          }
          const hook = { ...JSON.parse(body), is_enabled: true };
          hooks.set(url + '/' + ++id, hook);
          return { statusCode: 201, body: JSON.stringify({ ...hook, id, secret: 'fixture' }) };
        }
        if (!hooks.has(url)) return { statusCode: 404, body: '{"detail":"Missing."}' };
        if (method === 'DELETE') {
          if (fixture.refuse) return { statusCode: 403, body: { detail: 'Rejected tok-fix' } };
          hooks.delete(url);
          return { statusCode: 204, body: '' };
        }
        return { statusCode: 200, body: hooks.get(url) };
      },
    },
  };
  return Object.assign(fixture, {
    create: () => methods.create.call(context), check: () => methods.checkExists.call(context),
    remove: () => methods.delete.call(context),
  });
}

test('test teardown in a different mode deletes only the hook for its callback', async () => {
  const f = lifecycle();
  await f.create();
  f.callback = testing;
  f.mode = 'manual';
  await f.create();
  f.mode = 'trigger';
  await f.remove();
  assert.deepEqual(f.calls.filter(call => call.startsWith('DELETE')), ['DELETE ' + farm + '/api/automation/hooks/2']);
  assert.equal(f.hooks.size, 1);
  f.callback = prod;
  assert.equal(await f.check(), true);
  f.callback = testing;
  await f.remove();
  assert.deepEqual(f.calls.filter(call => call.startsWith('DELETE')), [2, 1].map(id => 'DELETE ' + farm + '/api/automation/hooks/' + id));
  assert.equal(f.hooks.size, 0);
});

test('moving the callback registers the new address and removes obsolete hooks', async () => {
  const f = lifecycle();
  await f.create();
  f.callback = prod.replace('/custom/', '/new/');
  assert.equal(await f.check(), false);
  await f.create();
  assert.deepEqual([...f.hooks.values()].map(h => h.target_url.split('?')[0]), [f.callback]);
  assert.equal(await f.check(), true);
});

for (const retry of ['check', 'create', 'remove'] as const) {
  test('farm change makes no request to the previous farm during ' + retry, async () => {
    const f = lifecycle();
    await f.create();
    const old = farm + '/api/automation/hooks/1';
    f.hooks.get(old)!.is_enabled = false;
    const previous = f.data.registrations![prod].registration;
    f.farm = otherFarm;
    f.calls.length = 0;
    await f[retry]();
    assert.ok(f.calls.every(call => call.split(' ')[1].startsWith(otherFarm + '/api/')));
    assert.ok(!f.calls.includes('DELETE ' + otherFarm + '/api/automation/hooks/1'));
    // The check alone leaves the previous farm's registration working; create and remove retire it.
    assert.deepEqual(f.data.retired, retry === 'check' ? undefined : [previous]);
    if (retry === 'check') assert.equal(f.data.registrations![prod].registration, previous);
    assert.equal(f.hooks.has(old), true);
    assert.equal(f.hooks.size, retry === 'create' ? 2 : 1);
  });
}

test('refused replacement cleanup retires the id without retrying on later lifecycle calls', async () => {
  const f = lifecycle();
  await f.create();
  const old = f.data.registrations![prod].registration;
  f.refuse = true;
  await f.create();
  assert.deepEqual(f.data.retired, [old]);
  f.refuse = false;
  assert.equal(await f.check(), true);
  await f.create();
  await f.remove();
  assert.equal(f.calls.filter(call => call === 'DELETE ' + farm + '/api/automation/hooks/1').length, 1);
  assert.equal(f.hooks.size, 1);
});

test('a 409 on replacement preserves the working hook and static data', async () => {
  const f = lifecycle();
  await f.create();
  const state = structuredClone(f.data);
  const hooks = structuredClone(f.hooks);
  f.hookLimit = f.hooks.size;
  f.calls.length = 0;
  await assert.rejects(f.create(), {
    status: 409, message: 'You already have 20 automation hooks here. Delete one to add another.',
  });
  assert.deepEqual(f.calls, ['POST ' + farm + '/api/automation/hooks']);
  assert.deepEqual(f.data, state);
  assert.deepEqual(f.hooks, hooks);
  assert.equal(await f.check(), true);
});

test('deactivation after a callback move cleans every stored callback even if deletion is refused', async () => {
  for (const refused of [false, true]) {
    const f = lifecycle();
    await f.create();
    f.mode = 'manual';
    f.callback = testing;
    await f.create();
    const previous = [prod, testing].map(url => f.data.registrations![url].registration);
    f.refuse = refused;
    f.callback = 'https://moved.example/production';
    assert.equal(await f.remove(), true);
    assert.deepEqual(f.calls.slice(2), [1, 2].map(id => 'DELETE ' + farm + '/api/automation/hooks/' + id));
    assert.deepEqual(f.data.registrations, {});
    assert.deepEqual(f.data.retired, previous);
    assert.equal(f.hooks.size, refused ? 2 : 0);
  }
});

test('teardown identifies the stored farm and hook even when credentials or deletion fail', async () => {
  const f = lifecycle();
  f.credentials = false;
  assert.equal(await f.remove(), true);
  f.credentials = true;
  await f.create();
  const old = f.data.registrations![prod].registration;
  for (const available of [false, true]) {
    f.credentials = available;
    f.refuse = true;
    await assert.rejects(f.remove(), error => {
      assert.ok(error.message.includes(farm + '/api'));
      assert.match(error.message, /\b1\b/);
      assert.ok(error.message.includes('Delete this hook in ODIN under Settings, Automation hooks.'));
      assert.ok(!error.message.includes('tok-fix'));
      return true;
    });
    assert.equal(f.hooks.size, 1);
  }
  f.refuse = false;
  await f.remove();
  assert.deepEqual(f.data.retired, [old]);
  assert.deepEqual(f.data.registrations, {});
  assert.equal(f.hooks.size, 1);
});

test('moving to another host retires both callbacks on the previous host', async () => {
  const f = lifecycle();
  await f.create();
  f.mode = 'manual';
  f.callback = testing;
  await f.create();
  f.mode = 'trigger';
  f.callback = prod.replace('workflow.example', 'moved.example');
  await f.create();
  assert.deepEqual([...f.hooks.values()].map(h => h.target_url.split('?')[0]), [f.callback]);
});

test('an upstream helper error keeps the ODIN status and redacts its token', async () => {
  const context = {
    async getCredentials() { return { baseUrl: farm, apiToken: 'tok-fix' }; },
    helpers: { async httpRequest() { return { statusCode: 403, body: '{"detail":"Denied tok-fix"}' }; } },
  };
  await assert.rejects(new OdinTrigger().methods.loadOptions.loadEvents.call(context),
    { status: 403, message: 'Denied …' });
});

test('known limits explain how to remove disabled and enabled orphan hooks', () => {
  const limits = readFileSync(new URL('../README.md', import.meta.url), 'utf8').split('## Known limits')[1];
  for (const term of [/disabled/i, /farm/i, /organi[sz]ation/i, /refus/i, /Settings.*Automation hooks/i,
    /enabled/i, /next delivery/i, /410/]) assert.match(limits, term);
});
