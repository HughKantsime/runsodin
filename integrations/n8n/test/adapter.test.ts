import assert from 'node:assert/strict';
import { createHmac } from 'node:crypto';
import { test } from 'node:test';
import { OdinTrigger } from '../nodes/OdinTrigger/OdinTrigger.node.ts';
import { OdinApi } from '../credentials/OdinApi.credentials.ts';

test('the configured event picker displays new ODIN events without a package update', async t => {
  const trigger = new OdinTrigger();
  const picker = trigger.description.properties.find(option => option.name === 'events');
  assert.equal(picker?.type, 'multiOptions');
  assert.equal(picker?.required, true);
  assert.equal(picker?.options, undefined);
  const loader = picker?.typeOptions?.loadOptionsMethod;
  assert.equal(typeof loader, 'string');
  const credential = new OdinApi();
  t.mock.method(globalThis, 'fetch', async (url: string, init: RequestInit) => {
    assert.equal(url, 'https://odin.example/api/automation/events');
    assert.equal(new Headers(init.headers).get('X-API-Key'), 'fixture-token');
    return Response.json([{ label: 'New on this installation', event: 'new_on_this_installation', sample: {} }]);
  });
  const options = await trigger.methods.loadOptions[loader].call({
    async getCredentials(name: string) {
      assert.equal(name, credential.name);
      return { baseUrl: 'https://odin.example', apiToken: 'fixture-token' };
    },
  });
  assert.deepEqual(options, [{ name: 'New on this installation', value: 'new_on_this_installation' }]);
});

test('the webhook adapter sends HTTP responses and emits only authenticated raw bytes', async () => {
  const trigger = new OdinTrigger();
  const subscription = { registration: 'active', hookId: 5, secret: 'fixture' };
  const testSubscription = { registration: 'testing', hookId: 6, secret: 'test-fixture' };
  const raw = Buffer.from('{ "id": "event" }');
  const now = Math.floor(Date.now() / 1000);
  const signature = (key: string) => 't=' + now + ',v1=' + createHmac('sha256', key).update(now + '.').update(raw).digest('hex');
  let statusCode;
  let ended = false;
  let mode = 'webhook';
  const request = {
    query: { registration: 'active' },
    headers: { 'x-odin-signature': signature(subscription.secret) },
    body: { id: 'event' }, rawBody: undefined as Buffer | undefined,
    async readRawBody() { this.rawBody = raw; },
  };
  const context = {
    getMode: () => mode,
    getWorkflowStaticData: (scope: string) => {
      assert.equal(scope, 'node');
      return { subscription, testSubscription };
    },
    getRequestObject: () => request,
    getResponseObject: () => ({
      status(status: number) { statusCode = status; return this; },
      end() { ended = true; },
    }),
  };
  const good = await trigger.webhook.call(context);
  assert.ok(ended);
  assert.equal(statusCode, 200);
  assert.equal(good.noWebhookResponse, true);
  assert.equal(good.workflowData?.[0][0].json.id, 'event');
  request.headers['x-odin-signature'] = 'invalid';
  assert.deepEqual(await trigger.webhook.call(context), { noWebhookResponse: true });
  assert.equal(statusCode, 401);
  request.query.registration = 'retired';
  assert.deepEqual(await trigger.webhook.call(context), { noWebhookResponse: true });
  assert.equal(statusCode, 410);
  mode = 'manual';
  request.query.registration = 'testing';
  request.headers['x-odin-signature'] = signature(testSubscription.secret);
  assert.equal((await trigger.webhook.call(context)).workflowData?.[0][0].json.id, 'event');
  assert.equal(statusCode, 200);
});
