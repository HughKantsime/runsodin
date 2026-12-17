import { useTranslation } from '../../contexts/I18nContext'
import { english, type Translate } from '../../i18n/translate'
import { displayNumber } from '../archives/timelapseLabels'
import { useEffect, useState } from 'react'
import { useQuery } from '@tanstack/react-query'
import { timelapses, type TimelapseCaptureStatus } from '../../api/cameras'

function ago(iso: string | null | undefined, nowMs: number, t: Translate): string | null {
  if (!iso) return null
  const then = Date.parse(iso)
  if (Number.isNaN(then)) return null
  const seconds = Math.max(0, Math.round((nowMs - then) / 1000))
  if (seconds < 60) return t('tl.seconds_ago', { value: seconds })
  if (seconds < 3600) return t('tl.minutes_ago', { value: Math.floor(seconds / 60) })
  return t('tl.hours_ago', { value: displayNumber(Math.floor(seconds / 3600), t) })
}

/** Returns null for anything that is not a capture-status block, so no line is shown. */
export function describeTimelapseStatus(status: unknown, nowMs: number, t: Translate = english): string | null {
  const s = status as Partial<TimelapseCaptureStatus> | null | undefined
  if (!s || typeof s.enabled !== 'boolean' || typeof s.capturing !== 'boolean') return null
  if (!s.enabled) return t('tl.off')
  if (s.capturing) {
    const count = typeof s.frames_captured === 'number' ? s.frames_captured : 0
    const number = displayNumber(count, t)
    const age = ago(s.last_frame_at, nowMs, t)
    const description = age ? t('tl.capture', { count, number, age }) : t('tl.no_frame', { count, number })
    return s.last_error ? t('tl.capture_error', { status: description, error: s.last_error }) : description
  }
  return s.last_error ? t('tl.not_recording', { error: s.last_error }) : t('tl.waiting_print')
}

export default function TimelapseStatusLine({ printerId }: { printerId: number }) {
  const { t } = useTranslation()
  const { data, isError } = useQuery({
    queryKey: ['timelapse-status', printerId],
    queryFn: ({ signal }) => timelapses.captureStatus(printerId, signal),
    refetchInterval: 10000,
    retry: false,
  })
  const [now, setNow] = useState(() => Date.now())
  useEffect(() => {
    const timer = setInterval(() => setNow(Date.now()), 5000)
    return () => clearInterval(timer)
  }, [])
  // A refused or failed request (for example controlled work) shows no line; the query keeps its
  // last good answer after an error, so that is dropped too: an old "Recording" must never linger.
  const text = isError ? null : describeTimelapseStatus(data, now, t)
  if (!text) return null
  return <p className="mt-2 text-xs text-[var(--brand-text-secondary)]" data-testid="timelapse-status">{text}</p>
}
