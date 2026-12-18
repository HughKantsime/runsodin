import { useTranslation } from '../../contexts/I18nContext'
import { useRef, useState } from 'react'
import { Link } from 'react-router-dom'
import { useQueryClient } from '@tanstack/react-query'
import { fetchAPI } from '../../api/client'
import { canAccessPage, canDo, getCurrentUser } from '../../permissions'
import { isOnline, isPausedState } from '../../utils/shared'
import { displayName } from '../../utils/displayName'
import type { Printer, PrintJob, Alert } from '../../types'
import { activePrint, needsYou, number, utc } from './data'
import { formatMinutesAgo } from '../../utils/relativeTime'

import { activeControl, controlActivity, useControlDeadlines, controlLabel, pendingMessage, unavailableMessage, type ControlReceipt } from '../../utils/printControl'

export function mayResume(printer: Printer) {
  const user = getCurrentUser()
  return !!user && ['operator', 'admin'].includes(user.role) && canDo('printers.edit') && controlActivity(printer) === 'paused' && isOnline(printer)
    && printer.org_id !== undefined && ((user.role === 'admin' && !user.group_id) || printer.org_id === null || printer.org_id === user.group_id)
    && !!printer.api_host && ['bambu', 'moonraker', 'prusalink', 'octoprint', 'elegoo', 'elegoo_cc2'].includes(printer.api_type || '')
    && (printer.api_type !== 'elegoo_cc2' || printer.experimental_actions_enabled === true)
    && (printer.api_type === 'moonraker' || printer.api_type === 'elegoo' || printer.has_api_key)
}
function Resume({ printer }: { printer: Printer }) {
  const { t } = useTranslation()
  const client = useQueryClient()
  const [pending, setPending] = useState(false)
  const [outcome, setOutcome] = useState('')
  const busy = useRef(false)
  async function resume() {
    if (busy.current || activeControl(printer)?.action === 'resume' || !mayResume(printer)) return
    busy.current = true; setPending(true); setOutcome('')
    try {
      const result = await fetchAPI<ControlReceipt>(`/printers/${printer.id}/resume`, { method: 'POST' })
      setOutcome(result.success === true ? result.message || t('floor.requested') : t('floor.resume_failed'))
      await client.invalidateQueries({ queryKey: ['printers'] })
      client.invalidateQueries({ queryKey: ['print-jobs'] })
    } catch (error) {
      setOutcome(printer.api_type === 'elegoo_cc2' && error instanceof Error ? error.message : t('floor.resume_check'))
    }
    finally { busy.current = false; setPending(false) }
  }
  if (printer.unavailable_controls?.includes('resume')) return <p>{unavailableMessage('resume', t)}</p>
  return <div><button type="button" className="f-primary" disabled={pending || activeControl(printer)?.action === 'resume'} onClick={resume}>{pending ? t('floor.requesting') : controlLabel(printer, 'resume', t)}</button>{outcome && <p role="status">{outcome}</p>}</div>
}
/** Use server-written alert copy. No frontend HMS/runout decoding or guessed pause timestamp. */
export default function NeedsYouBanner({ printers, prints = [], alerts = [], cameraIds = [], now = Date.now() }: { printers: Printer[]; prints?: PrintJob[]; alerts?: Alert[]; cameraIds?: number[]; now?: number }) {
  const { t, formatLocale } = useTranslation()
  useControlDeadlines(printers)
  const attention = printers.filter(needsYou)
  return <section id="needs-you" className="f-needs" aria-label={t('floor.needs')}>
    {attention.map(printer => {
      const job = activePrint(printer, prints)
      const alert = alerts.filter(a => a.condition_active !== false && a.printer_id === printer.id && ['print_paused', 'printer_error'].includes(a.alert_type)
        && (!job?.started_at || utc(a.created_at) >= utc(job.started_at)))
        .sort((a, b) => utc(b.created_at) - utc(a.created_at))[0]
      const age = alert ? Math.floor((now - utc(alert.created_at)) / 60000) : null
      const name = printer.nickname || printer.name
      const status = isPausedState(printer) ? t('printers.paused') : t('floor.needs')
      const title = `${name}${name.toLowerCase().includes(status.toLowerCase()) ? '' : ` · ${status}`}: ${alert?.message || t('floor.check')}`
      const detail = [job ? displayName(job, t('common.unnamed_print')) : printer.current_print_display_name,
        job?.awaiting_confirmation ? t('floor.confirmation') : job && number(job.progress_percent) ? `${job.progress_percent}%` : '',
        age !== null && Number.isFinite(age) && age >= 0 ? t('floor.reported', { age: formatLocale ? new Intl.RelativeTimeFormat(formatLocale).format(
          age < 60 ? -age : age < 2880 ? -Math.floor(age / 60) : -Math.floor(age / 1440),
          age < 60 ? 'minute' : age < 2880 ? 'hour' : 'day') : formatMinutesAgo(age) }) : '',
      ].filter(Boolean).join(' · ')
      return <article id={`needs-you-${printer.id}`} key={printer.id} className="f-attention">
        <div className="f-attention-copy"><h2 title={title}>{title}</h2>
          {pendingMessage(printer, t) && <p>{pendingMessage(printer, t)}</p>}
          {detail && <p className="f-mono" title={detail}>{detail}</p>}
        </div>
        <div className="f-actions">{canAccessPage('alerts') && <Link className="f-button" to="/alerts">{t('nav.alerts')}</Link>}{mayResume(printer) && <Resume printer={printer} />}{cameraIds.includes(printer.id) && canAccessPage('cameras') && <Link className="f-button" to={`/cameras/${printer.id}`}>{t('floor.camera')}</Link>}</div>
      </article>
    })}
  </section>
}
