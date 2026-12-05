const { normaliseBaseUrl, verifySignature, toItem, errorSentence } = require('./odin');

function addApiKey(request, z, bundle) {
  const root = normaliseBaseUrl(bundle.authData.baseUrl);
  const url = new URL(request.url);
  if (url.href === root || url.href.startsWith(root + '/') || url.href.startsWith(root + '?')) {
    request.headers = { ...request.headers, 'X-API-Key': bundle.authData.apiToken };
    request.redirect = 'manual';
  }
  return request;
}

function checkResponse(response, z, bundle) {
  if (response.status >= 200 && response.status < 300) return response;
  let body;
  try {
    body = response.json;
  } catch {
    // A reverse proxy may return an HTML error page.
  }
  const error = new Error(errorSentence(response.status, body, bundle.authData.apiToken));
  error.status = response.status;
  throw error;
}

function request(z, bundle, path, method = 'GET', body) {
  return z.request({
    url: normaliseBaseUrl(bundle.authData.baseUrl) + path,
    method,
    skipThrowForStatus: true,
    ...(body && { headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(body) }),
  });
}

// Event codes are plain words. Anything else is refused before it can shape a request path.
function eventCode(bundle) {
  const event = bundle.inputData.event;
  if (typeof event !== 'string' || !/^[A-Za-z0-9_-]+$/.test(event)) throw new Error('Select an event from the list.');
  return event;
}

async function testConnection(z, bundle) {
  const response = await request(z, bundle, '/auth/me');
  return response.json;
}

async function listEvents(z, bundle) {
  const response = await request(z, bundle, '/automation/events');
  return response.json.map(({ event, label }) => ({ id: event, name: label }));
}

async function subscribe(z, bundle) {
  const response = await request(z, bundle, '/automation/hooks', 'POST', {
    target_url: bundle.targetUrl, events: [eventCode(bundle)], name: 'Zapier',
  });
  const { id, secret } = response.json;
  return { id, secret };
}

async function unsubscribe(z, bundle) {
  try {
    await request(z, bundle, '/automation/hooks/' + encodeURIComponent(bundle.subscribeData.id), 'DELETE');
  } catch (error) {
    if (error.status !== 404) throw error;
  }
  return {};
}

function receiveEvent(z, bundle) {
  const raw = bundle.rawRequest;
  const signatures = Object.entries(raw?.headers || {}).filter(([name]) => /^(?:http-)?x-odin-signature$/i.test(name));
  if (signatures.length !== 1 || !verifySignature(bundle.subscribeData?.secret, signatures[0][1],
    raw.content, Math.floor(Date.now() / 1000))) return [];
  let payload;
  try {
    payload = JSON.parse(Buffer.from(raw.content).toString('utf8'));
  } catch {
    return [];
  }
  if (!payload || typeof payload !== 'object' || Array.isArray(payload)) return [];
  return [toItem(payload)];
}

async function listSamples(z, bundle) {
  const response = await request(z, bundle, '/automation/samples/' + eventCode(bundle));
  return [].concat(response.json).map(toItem);
}

const eventList = {
  key: 'event_list',
  noun: 'Event',
  display: { label: 'List Farm Events', description: 'Lists the events available on your farm.', hidden: true },
  operation: {
    perform: listEvents,
    sample: { id: 'print_complete', name: 'Print completed' },
  },
};

const farmEvent = {
  key: 'farm_event',
  noun: 'Farm Event',
  display: { label: 'New Farm Event', description: 'Triggers when the selected event happens on your farm.' },
  operation: {
    type: 'hook',
    inputFields: [{ key: 'event', label: 'Event', required: true, dynamic: 'event_list.id.name' }],
    performSubscribe: subscribe,
    performUnsubscribe: unsubscribe,
    perform: receiveEvent,
    performList: listSamples,
    sample: toItem({
      id: '00000000-0000-4000-8000-000000000001', event: 'print_complete',
      occurred_at: '2026-01-01T12:00:00+00:00', org_id: 1,
      title: 'Print completed', message: 'Print completed.', severity: 'info',
      printer: { id: 1, name: 'Printer 1' }, job: { id: 1, name: 'Sample print', status: 'completed' },
    }),
    outputFields: [
      { key: 'printer_id', label: 'Printer ID', type: 'integer' },
      { key: 'printer_name', label: 'Printer Name', type: 'string' },
      { key: 'job_id', label: 'Job ID', type: 'integer' },
      { key: 'job_name', label: 'Job Name', type: 'string' },
      { key: 'job_status', label: 'Job Status', type: 'string' },
    ],
  },
};

function buildApp(version, platformVersion) {
  return {
    version, platformVersion,
    authentication: {
      type: 'custom',
      fields: [
        { key: 'baseUrl', label: 'ODIN Address', type: 'string', required: true,
          helpText: 'Enter the public HTTPS address of your ODIN installation.' },
        { key: 'apiToken', label: 'API Token', type: 'password', required: true },
      ],
      test: testConnection,
      connectionLabel: '{{bundle.inputData.username}}',
    },
    beforeRequest: [addApiKey],
    afterResponse: [checkResponse],
    triggers: { event_list: eventList, farm_event: farmEvent },
  };
}

module.exports = { buildApp };
