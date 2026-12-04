import { createHmac, timingSafeEqual } from 'node:crypto';

export function normaliseBaseUrl(baseUrl: string): string {
  let url: URL;
  try {
    url = new URL(baseUrl.trim());
  } catch {
    throw new Error('Enter the web address of your ODIN installation.');
  }
  if (!['http:', 'https:'].includes(url.protocol) || url.username || url.password || url.search || url.hash) {
    throw new Error('Enter an HTTP or HTTPS address without credentials, a query, or a fragment.');
  }
  const path = url.pathname.replace(/\/+$/, '');
  url.pathname = path.endsWith('/api') ? path : path + '/api';
  return url.href;
}

export type Payload = {
  [key: string]: unknown;
  printer?: { id: number; name: string } | null;
  job?: { id: number; name: string; status: string } | null;
};

type Hook = { id: number; name: string; events: string[]; is_enabled: boolean };
type EventOption = { event: string; label: string; sample: Payload };

export class OdinError extends Error {
  status: number;

  constructor(status: number, message: string) {
    super(message);
    this.status = status;
  }
}

export class OdinClient {
  readonly apiRoot: string;
  private token: string;
  private fetcher: typeof fetch;

  constructor(baseUrl: string, token: string, fetcher: typeof fetch = fetch) {
    this.apiRoot = normaliseBaseUrl(baseUrl);
    this.token = token;
    this.fetcher = fetcher;
  }

  atRoot(apiRoot: string) {
    return apiRoot === this.apiRoot ? this : new OdinClient(apiRoot, this.token, this.fetcher);
  }

  private async request<T>(path: string, method = 'GET', body?: object): Promise<T> {
    const headers: Record<string, string> = { 'X-API-Key': this.token };
    if (body) headers['Content-Type'] = 'application/json';
    let response: Response;
    try {
      response = await this.fetcher(this.apiRoot + path, {
        method, headers, body: JSON.stringify(body), redirect: 'manual',
      });
    } catch {
      throw new Error('Could not reach ODIN. Check the address and connection.');
    }
    if (!response.ok) {
      const error = await response.json().catch(() => null);
      const fallback = `ODIN returned HTTP ${response.status}.`;
      const detail = typeof error?.detail === 'string' && error.detail.trim() ? error.detail : fallback;
      throw new OdinError(response.status, this.token ? detail.replaceAll(this.token, '…') : detail);
    }
    if (response.status === 204) return undefined as T;
    return response.json();
  }

  me() { return this.request<Record<string, unknown>>('/auth/me'); }
  events() { return this.request<EventOption[]>('/automation/events'); }
  sample(event: string) { return this.request<Payload[]>('/automation/samples/' + encodeURIComponent(event)); }

  createHook(targetUrl: string, events: string[], name?: string) {
    return this.request<Hook & { secret: string }>('/automation/hooks', 'POST', {
      target_url: targetUrl, events, name: name?.trim() || undefined,
    });
  }

  getHook(id: number) { return this.request<Hook>('/automation/hooks/' + id); }

  async deleteHook(id: number) {
    try {
      await this.request<void>('/automation/hooks/' + id, 'DELETE');
    } catch (error) {
      if (!(error instanceof OdinError && error.status === 404)) throw error;
    }
  }
}

export function verifySignature(secret: string, header: unknown, rawBody: Uint8Array, nowSeconds: number, toleranceSeconds = 300) {
  if (!secret || typeof header !== 'string') return false;
  const parts = /^t=(\d+),v1=([a-fA-F0-9]{64})$/.exec(header);
  if (!parts || parts[0] !== header) return false;
  const timestamp = Number(parts[1]);
  if (!Number.isSafeInteger(timestamp) || !(Math.abs(nowSeconds - timestamp) <= toleranceSeconds)) return false;
  const digest = createHmac('sha256', secret).update(parts[1] + '.').update(rawBody).digest();
  return timingSafeEqual(digest, Buffer.from(parts[2], 'hex'));
}

export function toItem(payload: Payload) {
  return {
    ...payload,
    printer_id: payload.printer?.id ?? null,
    printer_name: payload.printer?.name ?? null,
    job_id: payload.job?.id ?? null,
    job_name: payload.job?.name ?? null,
    job_status: payload.job?.status ?? null,
  };
}
