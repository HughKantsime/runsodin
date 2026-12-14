import type { Printer } from '../types'
import type { Suggestion } from './jobCompletion'
import type { AttendedHoursWindowSummary } from './system'
import { fetchAPI } from './client'

type VisitPrinter = Pick<Printer, 'id' | 'name'>

export interface VisitRow {
  printer: VisitPrinter
  state: 'ready_now' | 'finishes_before_visit' | 'finishes_during_visit' | 'still_printing' | 'offline' | 'on_hold'
  clear_plate: NonNullable<Printer['plate_clear']>
  finishes_at: string | null
  next_job: {
    id: number
    name: string
    reason: string
    duration_hours: number | null
    ends_at: string | null
    ends_before_following_visit: boolean | null
  } | null
  reason?: string
  load: NonNullable<Suggestion['load']>
  filament: Suggestion['filament']
}

export interface NextVisit {
  visit: AttendedHoursWindowSummary | null
  reason?: string
  generated_at: string
  following_visit_start: string | null
  printers: VisitRow[]
  bring: { material: string; color: string; slots: number; printers: string[]; stock_g?: number | null }[]
  unknown: {
    printer: VisitPrinter
    reason: string
    required: { material: string | null; color: string | null }[]
  }[]
}

export const nextVisit = () => fetchAPI<NextVisit>('/visits/next')
