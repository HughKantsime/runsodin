import { useTranslation } from '../../contexts/I18nContext'
import { useEffect, useState } from 'react'
import { config as configApi } from '../../api'

// Treat API strings as untrusted display data. Only DNS origins are useful here;
// never expose IP literals, credentials, proxy lists, or arbitrary error details.
function displayOrigin(value: unknown): string | null {
  if (typeof value !== 'string' || /\s/.test(value)) return null
  try {
    const url = new URL(value)
    const labels = url.hostname.split('.')
    if (url.protocol !== 'https:' || url.username || url.password || url.search || url.hash
      || url.pathname !== '/' || labels.length < 2
      || !labels.every(label => /^[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?$/i.test(label))
      || !/^[a-z][a-z0-9-]*$/i.test(labels[labels.length - 1])) return null
    return url.origin
  } catch {
    return null
  }
}

export default function RemoteAccessStatus() {
  const { t } = useTranslation()
  const messages = {
    loading: t('accessStatus.loading_remote_access_status'),
    unavailable: t('accessStatus.remote_access_status_unavailable'),
    unset: t('accessStatus.remote_access_is_not_configured'),
    invalid: t('accessStatus.remote_access_url_is_unavailable_use_an'),
    connected: t('accessStatus.connected_through_the_configured_remote_url'),
    configured: t('accessStatus.remote_access_is_configured_open_the_server'),
  }
  const [url, setUrl] = useState<string | null>(null)
  const [tailnet, setTailnet] = useState(false)
  const [needsIce, setNeedsIce] = useState(false)
  const [check, setCheck] = useState<keyof typeof messages>('loading')
  useEffect(() => {
    const controller = new AbortController()
    let stopped = false
    const timer = setTimeout(() => {
      stopped = true
      controller.abort()
      setCheck('unavailable')
    }, 10000)
    configApi.getRemoteAccess(controller.signal).then(data => {
      if (stopped) return
      if (!data || typeof data.configured !== 'boolean') throw new Error('Invalid status')
      if (!data.configured) {
        setCheck('unset')
        return
      }
      const origin = displayOrigin(data.url)
      setUrl(origin)
      setTailnet(data.tailnet === true)
      setNeedsIce(data.tailnet === true && data.tailnet_ice_configured === false)
      setCheck(!origin ? 'invalid'
        : data.current_origin_verified === true ? 'connected'
          : 'configured')
    }).catch(() => {
      if (!stopped) setCheck('unavailable')
    }).finally(() => clearTimeout(timer))
    return () => { stopped = true; controller.abort(); clearTimeout(timer) }
  }, [])
  return <section className="mt-4 border-t border-[var(--brand-card-border)] pt-4" aria-label={t('accessStatus.remote_access')}>
    <h3 className="font-semibold">{t('accessStatus.remote_access')}</h3>
    {url && <p className="text-sm break-all">{t('accessStatus.ios_server_url')} <a className="inline-block min-h-6 underline" href={url}>{url}</a></p>}
    {url && tailnet && <p className="text-sm">{t('accessStatus.use_this_url_in_the_odin_app')}</p>}
    {url && needsIce && <p className="text-sm">{t('accessStatus.live_webrtc_video_over_tailscale_needs_odin')}</p>}
    <p role="status" className="text-sm text-[var(--brand-text-muted)]">{messages[check]}</p>
    {check === 'unset' && <p className="text-xs">{t('accessStatus.set_odin_public_url_using_the_remote')}</p>}
  </section>
}
