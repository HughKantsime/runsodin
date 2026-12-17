import { english, type Translate } from '../i18n/translate'

/** Poll background backup preparation using the same authorized request. */
async function preparedDownload(url: string, init: RequestInit, t: Translate): Promise<Response> {
  const deadline = Date.now() + 15 * 60 * 1000
  for (;;) {
    const response = await fetch(url, init)
    if (response.status !== 202) return response
    if (Date.now() >= deadline) throw new Error(t('controlledDownload.backup_preparation_timed_out_try_again'))
    await new Promise(resolve => setTimeout(resolve, 2000))
  }
}

/** Privileged downloads require a real acknowledgement when marks exist. */
export async function controlledDownload(url: string, kind: 'backup' | 'support bundle' | 'signed audit export', t: Translate = english): Promise<Response> {
  const response = await preparedDownload(url, { credentials: 'include' }, t)
  if (response.status !== 403) return response
  const error = await response.clone().json().catch(() => null)
  if (error?.detail?.code !== 'controlled_part_acknowledgement_required') return response
  const warning = kind === 'signed audit export'
    ? t('controlledDownload.this_signed_audit_export_contains_unredacted_controlled')
    : kind === 'backup'
    ? t('controlledDownload.this_backup_contains_controlled_work_including_work')
    : t('controlledDownload.this_support_bundle_excludes_controlled_rows_and')
  if (!window.confirm(warning)) throw new Error(t('controlledDownload.download_cancelled'))
  const [path, query] = url.split('?')
  const acknowledgeURL = `${path}/acknowledge${query ? `?${query}` : ''}`
  return preparedDownload(acknowledgeURL, { method: 'POST', credentials: 'include', headers: { 'X-ODIN-Controlled-Ack': 'true' } }, t)
}

/** Stage only after the server identifies controlled data and the admin acknowledges it. */
export async function controlledRestore(url: string, init: RequestInit, t: Translate = english): Promise<Response> {
  const response = await fetch(url, init)
  if (response.status !== 403) return response
  const error = await response.clone().json().catch(() => null)
  if (error?.detail?.code !== 'controlled_part_acknowledgement_required') return response
  if (!window.confirm(t('controlledDownload.this_restore_replaces_controlled_work_and_audience'))) {
    throw new Error(t('controlledDownload.restore_cancelled'))
  }
  const headers = new Headers(init.headers)
  headers.set('X-ODIN-Controlled-Ack', 'true')
  return fetch(`${url}?acknowledge_controlled=true`, { ...init, method: 'POST', headers })
}
