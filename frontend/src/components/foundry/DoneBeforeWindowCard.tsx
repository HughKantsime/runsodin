import { useTranslation } from '../../contexts/I18nContext'
import { useLicense } from '../../LicenseContext'
import { useEffect, useState } from 'react'
import { useQuery } from '@tanstack/react-query'
import { Link } from 'react-router-dom'
import { format } from 'date-fns'
import { config as configApi } from '../../api'
import type { Printer, PrintJob } from '../../types'
import { formatWindowEnd, printersDoneBefore } from '../../utils/attendedHours'
import { parseServerDate } from '../../utils/shared'

/** Floor header card: "Done before <end of current or next attended window>: N printers" with clickable list. */
export default function DoneBeforeWindowCard({
  printers,
  prints = [],
  now,
}: {
  printers: Printer[]
  prints?: PrintJob[]
  now: number
}) {
  const { t, formatLocale } = useTranslation()
  const { hasFeature } = useLicense()
  const [open, setOpen] = useState(false)
  const { data: configData, refetch } = useQuery({
    queryKey: ['config'],
    queryFn: configApi.get,
    staleTime: 30000,
    refetchInterval: 30000,
  })

  const attendedWindow = configData?.attended_hours?.enabled ? configData.attended_hours_window : null
  const boundary = attendedWindow?.active ? attendedWindow.end : attendedWindow?.start
  useEffect(() => {
    if (!boundary) return
    const delay = parseServerDate(boundary).getTime() - Date.now()
    if (!Number.isFinite(delay) || delay > 2_147_483_647) return
    const timer = setTimeout(() => { void refetch() }, Math.max(0, delay))
    return () => clearTimeout(timer)
  }, [boundary, refetch])

  // An open-ended window has no cutoff to count finishes against.
  if (!attendedWindow?.end) return null
  const endIso = attendedWindow.end
  const endMs = parseServerDate(endIso).getTime()
  if (!Number.isFinite(endMs) || endMs <= now) return null
  const finishing = printersDoneBefore(endMs, printers, prints, now)
  const endLabel = formatWindowEnd(endIso, now, formatLocale)
  const countLabel = t('window.count', { count: finishing.length })
  const [before, after] = (attendedWindow.active ? t('window.current', { end: endLabel }) : t('window.next', { end: endLabel })).split('{printers}')

  return (
    <section
      data-testid="done-before-window-card"
      aria-label={t('window.before', { end: endLabel })}
      className="f-done-window"
    >
      <button
        type="button"
        aria-expanded={open}
        onClick={() => setOpen(v => !v)}
        className="f-done-window-trigger"
      >
        <span>{before}<strong>{countLabel}</strong>{after}</span>
        <span className="f-secondary f-mono">{open ? t('window.hide') : t('window.show')}</span>
      </button>

      {hasFeature('visit_list') && <Link to="/visit" className="inline-flex items-center min-h-11 px-4 underline">{t('window.visit')}</Link>}
      {open && (
        <div className="f-done-window-list" data-testid="done-before-window-list">
          {finishing.length === 0 ? (
            <p className="f-secondary">{t('window.none', { end: endLabel })}</p>
          ) : (
            <ul>
              {finishing.map(({ printer, jobName, finishMs }) => (
                <li key={printer.id}>
                  <Link to={`/printers/${printer.id}`}>{printer.nickname || printer.name}</Link>
                  <span className="f-secondary">{jobName}</span>
                  <span className="f-mono">{format(new Date(finishMs), 'HH:mm')}</span>
                </li>
              ))}
            </ul>
          )}
        </div>
      )}
    </section>
  )
}
