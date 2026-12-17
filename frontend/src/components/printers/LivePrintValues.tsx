import { useTranslation } from '../../contexts/I18nContext'
import { useEffect, useReducer } from 'react'
import PrintProgress from './PrintProgress'
import { isPrintingState } from '../../utils/shared'
import type { Printer, PrintJob } from '../../types'

export function useSpeedModes() {
  const { t } = useTranslation()
  return [t('live.silent'), t('live.standard'), t('live.sport'), t('live.ludicrous')]
}

export function showPrinterReadings(printer: Pick<Printer, 'telemetry_at'>, job?: PrintJob | null) {
  return !!printer.telemetry_at || !job
}

export function useTelemetryAge(timestamp?: string | null) {
  const { t } = useTranslation()
  const [, tick] = useReducer(n => n + 1, 0)
  const age = Date.now() - Date.parse(timestamp || '')
  const minutes = age > 60000 ? Math.floor(age / 60000) : 0
  useEffect(() => {
    if (!timestamp) return
    const elapsed = Date.now() - Date.parse(timestamp)
    if (!Number.isFinite(elapsed)) return
    const next = minutes ? (minutes + 1) * 60000 : 60001
    const timer = setTimeout(tick, Math.max(1, next - elapsed))
    return () => clearTimeout(timer)
  }, [timestamp, minutes])
  return minutes ? t('live.age', { count: minutes, minutes }) : ''
}

type LivePrinter = Pick<Printer, 'telemetry_at' | 'mc_percent' | 'mc_remaining_time' | 'speed_percent' | 'speed_level' | 'api_type'> &
  Partial<Pick<Printer, 'gcode_state' | 'layer_num' | 'total_layer_num'>>

export default function LivePrintValues({ printer, foundry = false, layers = foundry }: { printer: LivePrinter; foundry?: boolean; layers?: boolean }) {
  const { t, formatLocale } = useTranslation()
  const age = useTelemetryAge(printer.telemetry_at)
  const speed = printer.speed_percent
  const mode = useSpeedModes()[(printer.speed_level ?? 0) - 1]
  const tone = age ? 'text-[var(--brand-text-muted)]' : 'text-[var(--brand-text-secondary)]'
  return <>
    <PrintProgress percent={printer.mc_percent} remainingMinutes={printer.mc_remaining_time} age={age} />
    {layers && printer.layer_num != null && printer.total_layer_num != null &&
      <p className={`f-mono ${tone}`}>{t('live.layer', { current: printer.layer_num, total: printer.total_layer_num, age })}</p>}
    {foundry && !age && printer.telemetry_at && printer.mc_remaining_time != null && isPrintingState(printer) &&
      <p className="f-mono">{t('floor.estimate', { time: new Date(Date.parse(printer.telemetry_at) + printer.mc_remaining_time * 60000)
        .toLocaleTimeString(formatLocale, { hour: '2-digit', minute: '2-digit' }) })}</p>}
    <p className={`printer-number text-xs ${tone} [overflow-wrap:anywhere]`}>
      {typeof speed === 'number' && Number.isFinite(speed) && speed >= 0 ? t('live.speed', { speed, age }) : t('live.speed_unknown')}
    </p>
    {printer.api_type === 'bambu' && <p className={`text-xs ${tone} [overflow-wrap:anywhere]`}>
      {mode ? t('live.mode', { mode, age }) : t('live.mode_unknown')}
    </p>}
  </>
}
