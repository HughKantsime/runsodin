import assert from 'node:assert/strict';
import { createHmac } from 'node:crypto';
import { test } from 'node:test';
import { normaliseBaseUrl, OdinClient, toItem, verifySignature } from '../src/odin.ts';

test('addresses resolve to one API root, including behind a reverse proxy', () => {
  for (const [address, expected] of [
    ['https://farm.example', 'https://farm.example/api'],
    ['https://farm.example/', 'https://farm.example/api'],
    ['https://farm.example/api', 'https://farm.example/api'],
    [' https://farm.example/api/ ', 'https://farm.example/api'],
    ['http://farm.example:8080/odin/', 'http://farm.example:8080/odin/api'],
  ]) assert.equal(normaliseBaseUrl(address), expected);
  for (const invalid of ['farm.example', 'ftp://farm.example', 'https://user@farm.example', 'https://farm.example/?a=1']) {
    assert.throws(() => normaliseBaseUrl(invalid));
  }
});

const token = 'fixture-token';
test('all client calls use the ODIN wire format and preserve response shapes', async () => {
  const hook = { id: 19, name: 'Job alerts', events: ['job_submitted'], is_enabled: true };
  const created = { ...hook, secret: 'fixture-key' };
  const payload = { id: 'occurrence' };
  const events = [{ event: 'job_submitted', label: 'Job submitted', sample: payload }];
  const expected = [
    ['GET', '/auth/me', undefined, { role: 'admin' }],
    ['GET', '/automation/events', undefined, events],
    ['POST', '/automation/hooks', { target_url: 'https://n.example/h', events: hook.events, name: hook.name }, created],
    ['GET', '/automation/hooks/19', undefined, hook],
    ['GET', '/automation/samples/new%2Fevent', undefined, [payload]],
    ['DELETE', '/automation/hooks/19', undefined, null],
  ] as const;
  let calls = 0;
  const client = new OdinClient('https://farm.example/api/', token, async (url, init) => {
    const [method, path, body, result] = expected[calls++];
    assert.equal(url, 'https://farm.example/api' + path);
    assert.equal(init?.method, method);
    assert.equal(init?.redirect, 'manual');
    const headers = new Headers(init?.headers);
    assert.equal(headers.get('X-API-Key'), token);
    assert.equal(headers.get('Content-Type'), body ? 'application/json' : null);
    assert.deepEqual(init?.body && JSON.parse(String(init.body)), body);
    return result === null ? new Response(null, { status: 204 }) : Response.json(result, { status: body ? 201 : 200 });
  });
  assert.deepEqual(await client.me(), { role: 'admin' });
  assert.deepEqual(await client.events(), events);
  assert.deepEqual(await client.createHook('https://n.example/h', hook.events, hook.name), created);
  assert.deepEqual(await client.getHook(19), hook);
  assert.deepEqual(await client.sample('new/event'), [payload]);
  await client.deleteHook(19);
  assert.equal(calls, expected.length);
});

test('an empty name lets ODIN choose its default', async () => {
  let sent;
  const client = new OdinClient('https://farm.example', token, async (_url, init) => {
    sent = JSON.parse(String(init?.body));
    return Response.json({ id: 1, secret: 'fixture-key' });
  });
  await client.createHook('https://n.example', ['new_event'], '   ');
  assert.deepEqual(sent, { events: ['new_event'], target_url: 'https://n.example' });
});

test('delete accepts 404, and other HTTP errors keep their status and safe detail', async () => {
  const failing = (status: number, detail?: string) => new OdinClient('https://farm.example', token,
    async () => Response.json({ detail }, { status }));
  await failing(404).deleteHook(1);
  await assert.rejects(failing(404).getHook(1), { status: 404 });
  await assert.rejects(failing(403, 'You need an administrator account.').deleteHook(1),
    { status: 403, message: 'You need an administrator account.' });
  await assert.rejects(failing(401, 'Rejected ' + token).events(), { status: 401, message: 'Rejected …' });
  await assert.rejects(failing(302).me(), { status: 302 });
});

const now = 1760000000;
const body = Buffer.from('{"message":"Pièce prête ☃"}');
// Mirrors automation_sender.send_one. Generated with:
// python3 -c 'import hashlib,hmac; print(hmac.new(b"fixture-key", b"1760000000." + "{\"message\":\"Pièce prête ☃\"}".encode(), hashlib.sha256).hexdigest())'
const digest = '85840972aec019a900faf2c28ff500147bad328809705c43ed685b3ae42ee196';
const header = `t=${now},v1=${digest}`;

test('Python signatures verify over original UTF-8 bytes and expire in both directions', () => {
  assert.equal(createHmac('sha256', 'fixture-key').update(String(now) + '.').update(body).digest('hex'), digest);
  for (const clock of [now, now + 300, now - 300]) assert.ok(verifySignature('fixture-key', header, body, clock));
  for (const clock of [now + 301, now - 301]) assert.equal(verifySignature('fixture-key', header, body, clock), false);
  assert.equal(verifySignature('fixture-key', header, body, now + 2, 1), false);
  assert.equal(verifySignature('another-key', header, body, now), false);
  assert.equal(verifySignature('fixture-key', header, Buffer.concat([body, Buffer.from('\n')]), now), false);
});

test('missing, duplicate, short and non-hex signatures fail closed', () => {
  for (const invalid of [undefined, null, [header], '', header + '\n', header + ',' + header,
    `t=x,v1=${digest}`, `t=${now},v1=z${digest.slice(1)}`, header.slice(0, -1), 'v1=' + digest]) {
    assert.equal(verifySignature('fixture-key', invalid, body, now), false);
  }
});

test('items preserve the payload and flatten present and absent printer and job details', () => {
  const event = { id: 'event-id', org_id: 3, printer: { id: 7, name: 'Press' }, job: { id: 2, name: 'Part', status: 'completed' } };
  assert.deepEqual(toItem(event), { ...event, printer_id: 7, printer_name: 'Press', job_id: 2, job_name: 'Part', job_status: 'completed' });
  for (const empty of [{}, { job: null, printer: null }]) {
    assert.deepEqual(toItem(empty), { ...empty, printer_id: null, printer_name: null, job_id: null, job_name: null, job_status: null });
  }
});
