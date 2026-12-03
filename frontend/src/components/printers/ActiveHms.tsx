import { hmsEvents, isHmsNotice, type HmsEvent } from '../../utils/hms'

export function HmsGroup({ entries, title }: { entries: HmsEvent[]; title: string }) {
  if (!entries.length) return null
  return <div>
    <h2 className="font-semibold">{title}</h2>
    <ul>{entries.map((e, i) => <li key={i}>
      {e?.message || e?.code?.toString() || 'Unrecognized printer code'} {e?.wiki_url && <a className="underline" href={e.wiki_url} target="_blank" rel="noreferrer">Bambu troubleshooting</a>}
    </li>)}</ul>
  </div>
}

export default function ActiveHms({ printer, noticesOnly = false, faultsShownWithActions = false }) {
  if (printer.api_type !== 'bambu') return null
  const events = hmsEvents(printer.hms_errors)
  const notices = events.filter(isHmsNotice)
  const noticeGroup = <HmsGroup entries={notices} title="Printer notices" />
  if (noticesOnly) return noticeGroup
  if (faultsShownWithActions && events.length > 0 && !notices.length && !printer.last_error_code) return null
  return <section className="my-4 space-y-2" aria-label="Printer health">
    {!faultsShownWithActions && <HmsGroup entries={events.filter(e => !isHmsNotice(e))} title="Active faults" />}
    {noticeGroup}
    {!events.length && <p>No active printer notices.</p>}
    {printer.last_error_code && <details><summary>Last seen code (history)</summary>
      <p>{printer.last_error_code}{printer.last_error_at ? ` — ${printer.last_error_at}` : ''}</p>
      <p>This is historical and does not indicate a current fault.</p>
    </details>}
  </section>
}
