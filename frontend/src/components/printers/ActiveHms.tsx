import { useTranslation } from '../../contexts/I18nContext'
import { hmsEvents, isHmsNotice, type HmsEvent } from '../../utils/hms'

export function HmsGroup({ entries, title }: { entries: HmsEvent[]; title: string }) {
  const { t } = useTranslation()
  if (!entries.length) return null
  return <div>
    <h2 className="font-semibold">{title}</h2>
    <ul>{entries.map((e, i) => <li key={i}>
      {e?.message || e?.code?.toString() || t('detail.code')} {e?.wiki_url && <a className="underline" href={e.wiki_url} target="_blank" rel="noreferrer">{t('detail.help')}</a>}
    </li>)}</ul>
  </div>
}

export default function ActiveHms({ printer, noticesOnly = false, faultsShownWithActions = false }) {
  const { t } = useTranslation()
  if (printer.api_type !== 'bambu') return null
  const events = hmsEvents(printer.hms_errors)
  const notices = events.filter(isHmsNotice)
  const noticeGroup = <HmsGroup entries={notices} title={t('detail.notices')} />
  if (noticesOnly) return noticeGroup
  if (faultsShownWithActions && events.length > 0 && !notices.length && !printer.last_error_code) return null
  return <section className="my-4 space-y-2" aria-label={t('detail.health')}>
    {!faultsShownWithActions && <HmsGroup entries={events.filter(e => !isHmsNotice(e))} title={t('fault.active')} />}
    {noticeGroup}
    {!events.length && <p>{t('detail.no_notices')}</p>}
    {printer.last_error_code && <details><summary>{t('detail.last')}</summary>
      <p>{printer.last_error_code}{printer.last_error_at ? ` — ${printer.last_error_at}` : ''}</p>
      <p>{t('detail.historical')}</p>
    </details>}
  </section>
}
