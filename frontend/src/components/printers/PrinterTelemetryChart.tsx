import { useTranslation } from '../../contexts/I18nContext'
import PageState from '../ui/PageState'
import { useState, useEffect } from 'react'
import { LineChart, Line, XAxis, YAxis, CartesianGrid, Tooltip, ResponsiveContainer, Legend } from 'recharts'
import { X } from 'lucide-react'
import { printerTelemetry } from '../../api'
import { fanSpeedDisplay, parseServerDate } from '../../utils/shared'

interface PrinterTelemetryChartProps {
  printerId: number
  /** Protocol of the printer; selects the fan unit (% or RPM). */
  apiType?: string | null
  onClose?: () => void
}

interface FormattedTelemetryPoint {
  time: string
  bed: number | null
  nozzle: number | null
  fan: number | null
  [key: string]: any // TODO: type this properly
}

export default function PrinterTelemetryChart({ printerId, apiType, onClose }: PrinterTelemetryChartProps) {
  const { t, formatLocale } = useTranslation()
  const fanUnit = (apiType || '').toLowerCase() === 'prusalink' ? 'RPM' : '%'
  const [data, setData] = useState<FormattedTelemetryPoint[]>([])
  const [hours, setHours] = useState(24)
  const [loading, setLoading] = useState(true)

  useEffect(() => {
    loadData()
  }, [printerId, hours])

  const loadData = async () => {
    setLoading(true)
    try {
      const result = await printerTelemetry.get(printerId, hours)
      const formatted = (result || []).map((d: any) => ({
        ...d,
        time: parseServerDate(d.recorded_at).toLocaleTimeString(formatLocale, { hour: '2-digit', minute: '2-digit' }),
        bed: d.bed_temp != null ? parseFloat(d.bed_temp.toFixed(1)) : null,
        nozzle: d.nozzle_temp != null ? parseFloat(d.nozzle_temp.toFixed(1)) : null,
        fan: fanSpeedDisplay(apiType, d.fan_speed)?.value ?? null,
      }))
      setData(formatted)
    } catch (err) {
      console.error('Failed to load telemetry data:', err)
    } finally {
      setLoading(false)
    }
  }

  return (
    <div className="rounded-md p-4" style={{ backgroundColor: 'var(--brand-card-bg)', border: '1px solid var(--brand-sidebar-border)' }}>
      <div className="flex items-center justify-between mb-3">
        <h4 className="text-sm font-semibold" style={{ color: 'var(--brand-text-primary)' }}>{t('service.print_telemetry')}</h4>
        <div className="flex items-center gap-2">
          {[6, 24, 48, 168].map(h => (
            <button
              key={h}
              onClick={() => setHours(h)}
              className={`px-2 py-1 rounded-md text-xs transition-colors ${hours === h ? 'bg-[var(--brand-primary)] text-white' : 'bg-[var(--brand-card-bg)] text-[var(--brand-text-secondary)] hover:bg-[var(--brand-card-border)]'}`}
            >
              {h < 48 ? t('library.hours', { value: h }) : t('service.value_d', { value: h / 24 })}
            </button>
          ))}
          {onClose && (
            <button aria-label={t('service.close_telemetry_chart')} onClick={onClose} className="ml-2 text-[var(--brand-text-muted)] hover:text-[var(--brand-text-primary)] text-xs"><X size={12} /></button>
          )}
        </div>
      </div>

      {loading ? (
        <PageState kind="loading" className="text-center py-8 text-[var(--brand-text-muted)] text-sm">{t('common.loading')}</PageState>
      ) : data.length === 0 ? (
        <div className="text-center py-8 text-[var(--brand-text-muted)] text-sm">{t('service.no_telemetry_data_data_is_recorded')}</div>
      ) : (
        <ResponsiveContainer width="100%" height={220}>
          <LineChart data={data}>
            <CartesianGrid strokeDasharray="3 3" stroke="var(--chart-grid)" />
            <XAxis dataKey="time" tick={{ fill: 'var(--chart-axis)', fontSize: 11 }} interval="preserveStartEnd" />
            <YAxis yAxisId="temp" tick={{ fill: '#EF4444', fontSize: 11 }} domain={['auto', 'auto']} label={{ value: '°C', position: 'insideLeft', fill: '#EF4444', fontSize: 11 }} />
            <YAxis yAxisId="fan" orientation="right" tick={{ fill: '#22C55E', fontSize: 11 }} domain={[0, 'auto']} label={{ value: fanUnit, position: 'insideRight', fill: '#22C55E', fontSize: 11 }} />
            <Tooltip
              contentStyle={{ backgroundColor: 'var(--chart-tooltip-bg)', border: 'none', boxShadow: 'var(--chart-tooltip-shadow)', borderRadius: '6px', fontSize: '12px' }}
              labelStyle={{ color: 'var(--chart-axis)' }}
            />
            <Legend wrapperStyle={{ fontSize: '11px' }} />
            <Line yAxisId="temp" type="monotone" dataKey="bed" stroke="#F59E0B" strokeWidth={2} dot={false} name={t('service.bed_c')} />
            <Line yAxisId="temp" type="monotone" dataKey="nozzle" stroke="#EF4444" strokeWidth={2} dot={false} name={t('service.nozzle_c')} />
            <Line yAxisId="fan" type="monotone" dataKey="fan" stroke="#22C55E" strokeWidth={1.5} dot={false} name={t('service.fan_speed_fanunit', { fanUnit })} />
          </LineChart>
        </ResponsiveContainer>
      )}
    </div>
  )
}
