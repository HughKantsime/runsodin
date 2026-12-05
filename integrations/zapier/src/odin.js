const { createHmac, timingSafeEqual } = require('node:crypto');

function normaliseBaseUrl(baseUrl) {
  let url;
  try {
    url = new URL(baseUrl.trim());
  } catch {
    throw new Error('Enter the public HTTPS address of your ODIN installation.');
  }
  if (url.protocol !== 'https:' || url.username || url.password || /[?#]/.test(url.href)) {
    throw new Error('Use an HTTPS address without credentials, a query, or a fragment.');
  }
  const path = url.pathname.replace(/\/+$/, '');
  url.pathname = path.endsWith('/api') ? path : path + '/api';
  return url.href;
}

function verifySignature(secret, header, rawBody, nowSeconds, toleranceSeconds = 300) {
  if (!secret || typeof secret !== 'string' || typeof header !== 'string') return false;
  if (typeof rawBody !== 'string' && !(rawBody instanceof Uint8Array)) return false;
  const parts = /^t=(\d+),v1=([a-fA-F0-9]{64})$/.exec(header);
  if (!parts || parts[0] !== header) return false;
  const timestamp = Number(parts[1]);
  if (!Number.isSafeInteger(timestamp) || !(Math.abs(nowSeconds - timestamp) <= toleranceSeconds)) return false;
  const expected = createHmac('sha256', secret).update(parts[1] + '.').update(rawBody).digest();
  return timingSafeEqual(expected, Buffer.from(parts[2], 'hex'));
}

function toItem(payload) {
  return {
    ...payload,
    printer_id: payload.printer?.id ?? null,
    printer_name: payload.printer?.name ?? null,
    job_id: payload.job?.id ?? null,
    job_name: payload.job?.name ?? null,
    job_status: payload.job?.status ?? null,
  };
}

function errorSentence(status, body, token) {
  // A validation refusal carries a list of problems, each with its own sentence.
  const listed = Array.isArray(body?.detail)
    ? body.detail.map(item => item?.msg).filter(msg => typeof msg === 'string' && msg.trim()).join(' ') : '';
  const detail = typeof body?.detail === 'string' && body.detail.trim()
    ? body.detail : listed || `ODIN returned HTTP ${status}.`;
  const sentence = token ? detail.replaceAll(token, '…') : detail;
  return sentence.replace(/\bodin_[A-Za-z0-9_-]+/gi, '…');
}

module.exports = { normaliseBaseUrl, verifySignature, toItem, errorSentence };
