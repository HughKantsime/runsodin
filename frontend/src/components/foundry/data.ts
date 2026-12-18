import { needsYou, state, fleetCounts } from '../../utils/fleetCounts'
import { useEffect, useState } from 'react'
import { useQuery } from '@tanstack/react-query'
import { printers, printJobs, alerts } from '../../api'
import { fetchAPI } from '../../api/client'
import { canAccessPage, getCurrentUser } from '../../permissions'
export { needsYou, state, fleetCounts }
import type { Printer, PrintJob, Job, Alert } from '../../types'

export const number = (value: unknown): value is number => typeof value === 'number' && Number.isFinite(value)
export function utc(value: unknown): number {
  if (typeof value !== 'string' || !value) return NaN
  return Date.parse(/(?:Z|[+-]\d{2}:?\d{2})$/i.test(value) ? value : `${value}Z`)
}
export function useNow() {
  const [now, setNow] = useState(Date.now)
  useEffect(() => { const timer = setInterval(() => setNow(Date.now()), 30000); return () => clearInterval(timer) }, [])
  return now
}
// needsYou, state and fleetCounts live in utils/fleetCounts (shared with the sidebar summary).
export function activePrint(printer: Printer, prints: PrintJob[]) {
  return prints.filter(job => job.printer_id === printer.id && job.status === 'running').sort((a, b) => b.id - a.id)[0]
}
export function currentFaultAlert(alerts: Alert[], printerId: number, job?: PrintJob) {
  // The printer payload has no timestamp for entering its current state.
  const started = utc(job?.started_at)
  return alerts.filter(a => a.condition_active !== false && a.printer_id === printerId && !a.is_dismissed && ['print_paused', 'printer_error'].includes(a.alert_type)
    && (Number.isFinite(started) ? utc(a.created_at) >= started : a.alert_type === 'print_paused' && a.condition_active === true))
    .sort((a, b) => utc(b.created_at) - utc(a.created_at) || b.id - a.id)[0]
}
const runningPrintsQuery = { queryKey: ['print-jobs', 'foundry-running'], queryFn: () => printJobs.list({ status: 'running', limit: 1000 }), refetchInterval: 30000 }
// The server returns one pause/error per printer in a single request. A noisy
// printer's history cannot crowd another paused printer out of the response.
const needsYouAlertsQuery = { queryKey: ['alerts', 'foundry'], queryFn: () => alerts.list({ needs_you: true }), refetchInterval: 30000 }
/** The alert any printer card gives as the reason a printer needs attention: the Floor's own queries and rule. */
export function useCurrentFaultAlert(printer: { id: number }, enabled = true) {
  const allowed = enabled && canAccessPage('alerts')
  const prints = useQuery({ ...runningPrintsQuery, enabled: allowed })
  const notices = useQuery({ ...needsYouAlertsQuery, enabled: allowed })
  if (!allowed) return undefined
  return currentFaultAlert(notices.data || [], printer.id, activePrint(printer as Printer, prints.data || []))
}
export function nextJob(printer: Printer, queue: Job[]) {
  return queue.find(job => job.next_on_printer && (job.printer_id ?? job.pinned_printer_id) === printer.id)
}
export function useFleet(orgId: number | null = null, options: { enabled?: boolean } = {}) {
  const userId = getCurrentUser()?.id ?? null
  return useQuery({ queryKey: ['printers', 'active', userId, orgId], queryFn: () => printers.list(true, '', orgId), refetchInterval: 30000, ...options })
}
export async function readQueue(): Promise<Job[]> {
  const result: Job[] = []
  for (let offset = 0; ; offset += 100) {
    const page = await fetchAPI<Job[]>(`/jobs?limit=100&offset=${offset}&include_next=true`)
    result.push(...page)
    if (page.length < 100) return result
  }
}
export function useFoundryQueue() {
  const user = getCurrentUser()
  const enabled = canAccessPage('jobs') || canAccessPage('timeline')
  return useQuery({ queryKey: ['jobs', 'foundry', user?.id, user?.group_id, enabled], queryFn: readQueue, enabled, refetchInterval: 30000 })
}
export function useFloorData() {
  const fleet = useFleet()
  const prints = useQuery(runningPrintsQuery)
  const queue = useFoundryQueue()
  const notices = useQuery({ ...needsYouAlertsQuery, enabled: canAccessPage('alerts') })
  return { fleet, prints, queue, notices }
}
