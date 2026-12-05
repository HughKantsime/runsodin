const assert = require('node:assert/strict');
const { createHmac } = require('node:crypto');
const { test } = require('node:test');
const { buildApp } = require('../src/app');

const app = buildApp('0.1.0', '15.0.0');
const hook = app.triggers.farm_event.operation;
const root = 'https://farm.example/site/api';
const bundle = {
  authData: { baseUrl: 'https://farm.example/site/', apiToken: 'tok-fix' },
  inputData: { event: 'new_event' },
  targetUrl: 'https://zap.example/hook',
  subscribeData: { id: 23, secret: 'fixture-key' },
};

function transport(status, json) {
  const calls = [];
  const z = {
    async request(options) {
      const request = app.beforeRequest[0](options, z, bundle);
      calls.push(request);
      return app.afterResponse[0]({ status, json, request }, z, bundle);
    },
  };
  return { z, calls };
}

test('custom authentication tests the connection and labels it with the ODIN username', async () => {
  const { z, calls } = transport(200, { username: 'alex', group_id: 3 });
  const auth = app.authentication;
  assert.equal(auth.type, 'custom');
  assert.deepEqual(auth.fields.map(f => [f.key, f.type, f.required]), [
    ['baseUrl', 'string', true], ['apiToken', 'password', true],
  ]);
  assert.equal(auth.connectionLabel, '{{bundle.inputData.username}}');
  assert.equal((await auth.test(z, bundle)).username, 'alex');
  assert.equal(calls.length, 1);
  assert.equal(calls[0].url, root + '/auth/me');
  assert.equal(calls[0].method, 'GET');
  assert.equal(calls[0].headers['X-API-Key'], bundle.authData.apiToken);
});

test('only requests inside the connected API root receive the key', () => {
  for (const url of [root, root + '?page=1', root + '/automation/events']) {
    const request = app.beforeRequest[0]({ url, headers: { Accept: 'application/json' } }, {}, bundle);
    assert.equal(request.headers['X-API-Key'], bundle.authData.apiToken);
    assert.equal(request.headers.Accept, 'application/json');
    assert.equal(request.redirect, 'manual');
  }
  for (const url of ['https://elsewhere.example/site/api', 'https://farm.example.evil.test/site/api',
    'http://farm.example/site/api', 'https://farm.example:8443/site/api', root + '-copy', root + '/../other']) {
    assert.equal(app.beforeRequest[0]({ url }, {}, bundle).headers?.['X-API-Key'], undefined);
  }
});

test('the hidden event list supplies the dynamic picker from the connected farm', async () => {
  const { z, calls } = transport(200, [{ event: 'new_event', label: 'New event', sample: { id: 'example' } }]);
  assert.ok(app.triggers.event_list.display.hidden);
  assert.deepEqual(await app.triggers.event_list.operation.perform(z, bundle), [{ id: 'new_event', name: 'New event' }]);
  assert.equal(calls[0].url, root + '/automation/events');
  assert.equal(hook.type, 'hook');
  assert.deepEqual(hook.inputFields.map(f => [f.key, f.required, f.dynamic]),
    [['event', true, 'event_list.id.name']]);
});

test('subscription registers one event and retains the hook ID and signing secret', async () => {
  const { z, calls } = transport(201, { ...bundle.subscribeData, is_enabled: true });
  assert.deepEqual(await hook.performSubscribe(z, bundle), bundle.subscribeData);
  assert.equal(calls.length, 1);
  assert.equal(calls[0].url, root + '/automation/hooks');
  assert.equal(calls[0].method, 'POST');
  assert.equal(calls[0].headers['Content-Type'], 'application/json');
  assert.deepEqual(JSON.parse(calls[0].body), { target_url: bundle.targetUrl, events: ['new_event'], name: 'Zapier' });
});

test('unsubscribe deletes its own hook and accepts an already removed hook', async () => {
  for (const status of [204, 404]) {
    const { z, calls } = transport(status);
    assert.deepEqual(await hook.performUnsubscribe(z, bundle), {});
    assert.equal(calls[0].method, 'DELETE');
    assert.equal(calls[0].url, root + '/automation/hooks/23');
  }
  await assert.rejects(hook.performUnsubscribe(transport(403, { detail: 'Access denied.' }).z, bundle),
    { status: 403, message: 'Access denied.' });
});

const content = '{ "id": "event-id", "title": "Pièce prête ☃", "printer": {"id": 7} }';
function delivery(headerName) {
  const time = Math.floor(Date.now() / 1000);
  const digest = createHmac('sha256', bundle.subscribeData.secret).update(time + '.' + content).digest('hex');
  return { ...bundle, rawRequest: { content, headers: { [headerName]: `t=${time},v1=${digest}` } },
    cleanedRequest: { id: 'different' } };
}

test('signed deliveries return the verified content, including with an Http-prefixed header', () => {
  for (const name of ['x-ODIN-signature', 'Http-X-Odin-Signature']) {
    const [item] = hook.perform({}, delivery(name));
    assert.equal(item.id, 'event-id');
    assert.equal(item.printer_id, 7);
    assert.equal(item.job_name, null);
  }
});

test('invalid signatures or absent subscription or raw data produce no items', () => {
  const signed = delivery('X-ODIN-Signature');
  for (const changes of [
    { subscribeData: undefined }, { rawRequest: undefined }, { rawRequest: { content, headers: {} } },
    { rawRequest: { ...signed.rawRequest, content: content + ' ' } },
    { rawRequest: { ...signed.rawRequest, headers: { ...signed.rawRequest.headers, 'Http-X-ODIN-Signature': 'other' } } },
  ]) assert.deepEqual(hook.perform({}, { ...signed, ...changes }), []);
});

test('every sample keeps its ID and has the same flattened fields as a delivery', async () => {
  const { z, calls } = transport(200, [JSON.parse(content), { id: 'second' }]);
  const items = await hook.performList(z, bundle);
  assert.equal(calls[0].url, root + '/automation/samples/new_event');
  assert.deepEqual(items.map(i => [i.id, i.printer_id]), [['event-id', 7], ['second', null]]);
  for (const field of ['printer_id', 'printer_name', 'job_id', 'job_name', 'job_status']) {
    assert.ok(hook.outputFields.some(f => f.key === field));
    assert.ok(field in hook.sample);
  }
});

test('an event that is not a plain code is refused before any request', async () => {
  const { z, calls } = transport(200, []);
  for (const event of ['../hooks', '..%2Fhooks', 'a/b', '', undefined]) {
    const odd = { ...bundle, inputData: { event } };
    await assert.rejects(hook.performList(z, odd), /Select an event/);
    await assert.rejects(hook.performSubscribe(z, odd), /Select an event/);
  }
  assert.equal(calls.length, 0);
});

test('a signed delivery that is not a JSON object produces no items, and one sample object is accepted', async () => {
  for (const body of ['{', 'null', '[1]', '7']) {
    const t = String(Math.floor(Date.now() / 1000));
    const v1 = createHmac('sha256', bundle.subscribeData.secret).update(t + '.' + body).digest('hex');
    const odd = { ...bundle, rawRequest: { content: body, headers: { 'X-ODIN-Signature': 't=' + t + ',v1=' + v1 } } };
    assert.deepEqual(hook.perform({}, odd), []);
  }
  const { z } = transport(200, { id: 'only' });
  assert.deepEqual((await hook.performList(z, bundle)).map(i => i.id), ['only']);
});

test('a validation refusal shows each of its sentences', () => {
  const refused = { status: 422, json: { detail: [{ msg: 'Value error, Select one or more events from the list.' }, { msg: 'Second.' }] } };
  assert.throws(() => app.afterResponse[0](refused, {}, bundle),
    { message: 'Value error, Select one or more events from the list. Second.' });
});

test('failed requests surface safe ODIN detail, including on lookup and redirect errors', async () => {
  for (const status of [302, 401, 404, 502]) {
    const { z, calls } = transport(status, { detail: 'Rejected ' + bundle.authData.apiToken + '.' });
    await assert.rejects(app.authentication.test(z, bundle), { status, message: 'Rejected ….' });
    assert.ok(calls[0].skipThrowForStatus);
  }
  const html = { status: 502, get json() { throw new SyntaxError(); } };
  assert.throws(() => app.afterResponse[0](html, {}, bundle), { message: 'ODIN returned HTTP 502.' });
});
