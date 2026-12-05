const assert = require('node:assert/strict');
const { test } = require('node:test');
const { normaliseBaseUrl, verifySignature, toItem, errorSentence } = require('../src/odin');

test('public HTTPS addresses resolve to the API root', () => {
  for (const [input, expected] of [
    ['https://farm.example', 'https://farm.example/api'],
    ['https://farm.example/', 'https://farm.example/api'],
    [' https://farm.example/api/ ', 'https://farm.example/api'],
    ['https://farm.example:8443/odin/', 'https://farm.example:8443/odin/api'],
    ['https://farm.example/odin/api', 'https://farm.example/odin/api'],
  ]) assert.equal(normaliseBaseUrl(input), expected);
  for (const input of [null, '', 'farm.example', 'http://farm.example', 'ftp://farm.example',
    'https://user@farm.example', 'https://farm.example/?q=1', 'https://farm.example/#page']) {
    assert.throws(() => normaliseBaseUrl(input));
  }
});

// Python fixture from the n8n suite, mirroring automation_sender.send_one.
const now = 1760000000;
const body = Buffer.from('{"message":"Pièce prête ☃"}');
const digest = '85840972aec019a900faf2c28ff500147bad328809705c43ed685b3ae42ee196';
const header = `t=${now},v1=${digest}`;

test('the Python signature authenticates exact bytes within the clock tolerance', () => {
  for (const clock of [now, now - 300, now + 300]) assert.ok(verifySignature('fixture-key', header, body, clock));
  for (const clock of [now - 301, now + 301]) assert.equal(verifySignature('fixture-key', header, body, clock), false);
  assert.equal(verifySignature('fixture-key', header, body, now + 2, 1), false);
  assert.equal(verifySignature('other', header, body, now), false);
  assert.equal(verifySignature('fixture-key', header, body.toString() + '\n', now), false);
});

test('missing or malformed signing data fails closed', () => {
  for (const value of [undefined, '', [header], header + '\n', header + ',' + header, header.slice(1),
    header.slice(0, -1), header.slice(0, -1) + 'g', 't=1,v1=']) {
    assert.equal(verifySignature('fixture-key', value, body, now), false);
  }
  for (const secret of ['', null]) assert.equal(verifySignature(secret, header, body, now), false);
  assert.equal(verifySignature('fixture-key', header, {}, now), false);
});

test('items keep the original ID and payload and flatten optional printer and job fields', () => {
  const payload = { id: 'event-id', title: 'Ready', printer: { id: 0, name: 'Press' },
    job: { id: 9, name: 'Part', status: 'completed' } };
  assert.deepEqual(toItem(payload), { ...payload, printer_id: 0, printer_name: 'Press',
    job_id: 9, job_name: 'Part', job_status: 'completed' });
  for (const empty of [{ id: 'event-id' }, { id: 'event-id', printer: null, job: null }]) {
    assert.deepEqual(toItem(empty), { ...empty, printer_id: null, printer_name: null,
      job_id: null, job_name: null, job_status: null });
  }
});

test('error sentences preserve safe detail and redact ODIN tokens', () => {
  assert.equal(errorSentence(403, { detail: 'Requires an administrator.' }), 'Requires an administrator.');
  assert.equal(errorSentence(401, { detail: 'Rejected odin_fix.' }), 'Rejected ….');
  for (const detail of [[], null, '  ']) assert.equal(errorSentence(502, { detail }), 'ODIN returned HTTP 502.');
});
