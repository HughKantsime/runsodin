import { useTranslation } from '../../contexts/I18nContext'
import PageState from '../ui/PageState'
import { useState, useEffect, useRef, useMemo } from 'react'
import { LineChart, Line, XAxis, YAxis, CartesianGrid, Tooltip, ResponsiveContainer, Legend } from 'recharts'
import { X } from 'lucide-react'
import type { AmsEnvironmentData } from '../../types'
import { getAmsEnvironment } from '../../api'

interface AmsEnvironmentChartProps {
  printerId: number
  onClose?: () => void
}

interface FormattedDataPoint {
  time: string
  temp: number | null
  humidity: number | null
  humidityPercent: number | null
  timestamp: number
}

export default function AmsEnvironmentChart({ printerId, onClose }: AmsEnvironmentChartProps) {
  const { t, formatLocale } = useTranslation()
  const [units, setUnits] = useState<AmsEnvironmentData['units']>({})
  const [labels, setLabels] = useState<Record<string, string>>({})
  const [selectedUnit, setSelectedUnit] = useState('')
  const [error, setError] = useState<string | null>(null)
  const [humidityUnit, setHumidityUnit] = useState<'level' | 'unknown'>('unknown')
  const generation = useRef(0)
  const [hours, setHours] = useState(24)
  const [loading, setLoading] = useState(true)

  useEffect(() => {
    generation.current += 1
    setUnits({})
    loadData()
    return () => { generation.current += 1 }
  }, [printerId, hours])

  const loadData = async () => {
    const requestGeneration = generation.current
    setLoading(true)
    setError(null)
    try {
      const result = await getAmsEnvironment(printerId, hours)
      if (requestGeneration !== generation.current) return
      const nextUnits = result?.units || {}
      setUnits(nextUnits)
      setLabels(result?.labels || {})
      setHumidityUnit(result?.humidity_unit === 'level' ? 'level' : 'unknown')
      setSelectedUnit(previous => Object.prototype.hasOwnProperty.call(nextUnits, previous) ? previous : Object.keys(nextUnits).sort((a,b) => Number(a)-Number(b))[0] || '')
    } catch {
      if (requestGeneration !== generation.current) return
      setError(t('service.could_not_load_ams_environment_data'))
    } finally {
      if (requestGeneration === generation.current) setLoading(false)
    }
  }

  const data = useMemo<FormattedDataPoint[]>(() => (units[selectedUnit] || []).map(d => {
    const timestamp = d.time.trim()
    const date = new Date(/(?:Z|[+-]\d{2}:?\d{2})$/i.test(timestamp) ? timestamp : `${timestamp}Z`)
    return {
      timestamp: date.getTime(),
      time: date.toLocaleString(formatLocale, { month: 'short', day: 'numeric', hour: '2-digit', minute: '2-digit' }),
      temp: d.temperature != null && Number.isFinite(d.temperature) ? Number(d.temperature.toFixed(1)) : null,
      humidityPercent: d.humidity_percent ?? null,
      humidity: d.humidity != null && Number.isFinite(d.humidity) ? Number(d.humidity.toFixed(1)) : null,
    }
  }).filter(d => Number.isFinite(d.timestamp)).sort((a,b) => a.timestamp-b.timestamp), [units, selectedUnit, formatLocale])
  const latest = data[data.length - 1]
  const humidityLabel = humidityUnit === 'level' ? t('service.humidity_level_1_5') : t('service.humidity_reported_value')

  return (
    <div className="rounded-md p-4" style={{ backgroundColor: 'var(--brand-card-bg)', border: '1px solid var(--brand-sidebar-border)' }}>
      <div className="flex items-center justify-between mb-3">
        <h4 className="text-sm font-semibold" style={{ color: 'var(--brand-text-primary)' }}>{t('service.ams_environment')}</h4>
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
            <button aria-label={t('service.close_ams_environment_chart')} onClick={onClose} className="ml-2 text-[var(--brand-text-muted)] hover:text-[var(--brand-text-primary)] text-xs"><X size={12} /></button>
          )}
        </div>
      </div>

      {!loading && !error && Object.keys(units).length > 0 && (
        <label className="text-xs text-[var(--brand-text-secondary)]">{t('service.ams_unit')}
          <select aria-label={t('service.ams_unit')} value={selectedUnit} onChange={e => setSelectedUnit(e.target.value)} className="ml-2 bg-[var(--brand-card-bg)] border border-[var(--brand-card-border)] rounded-md px-2 py-1">
            {Object.keys(units).sort((a,b) => Number(a)-Number(b)).map(unit => <option key={unit} value={unit}>{labels[unit] || t('service.ams_value', { value: Number(unit)+1 })}</option>)}
          </select>
        </label>
      )}
      {!loading && !error && latest?.humidityPercent != null && (
        <p className="text-xs text-[var(--brand-text-secondary)]">
          {latest.humidity == null ? t('ams.humidity') : t('service.humidity_level_humidity', { humidity: latest.humidity })} · {latest.humidityPercent}%
        </p>
      )}
      {loading ? (
        <PageState kind="loading" className="text-center py-8 text-[var(--brand-text-muted)] text-sm">{t('common.loading')}</PageState>
      ) : error ? (
        <div><p role="alert">{error}</p><button onClick={loadData}>{t('common.retry')}</button></div>
      ) : data.length === 0 ? (
        <PageState kind="empty" className="text-center py-8 text-[var(--brand-text-muted)] text-sm">{t('service.no_ams_environment_data_available')}</PageState>
      ) : (
        <ResponsiveContainer width="100%" height={200}>
          <LineChart data={data}>
            <CartesianGrid strokeDasharray="3 3" stroke="var(--chart-grid)" />
            <XAxis dataKey="time" tick={{ fill: 'var(--chart-axis)', fontSize: 11 }} interval="preserveStartEnd" />
            <YAxis yAxisId="temp" tick={{ fill: '#F59E0B', fontSize: 11 }} domain={['auto', 'auto']} label={{ value: '°C', position: 'insideLeft', fill: '#F59E0B', fontSize: 11 }} />
            <YAxis yAxisId="humidity" orientation="right" tick={{ fill: '#3B82F6', fontSize: 11 }} domain={humidityUnit === 'level' ? [1, 5] : ['auto', 'auto']} label={{ value: humidityUnit === 'level' ? t('service.level') : t('service.value'), position: 'insideRight', fill: '#3B82F6', fontSize: 11 }} />
            <Tooltip
              formatter={(value, name, item) => item.dataKey === 'humidity' && item.payload.humidityPercent != null
                ? [`${value} (${item.payload.humidityPercent}%)`, name] : [value, name]}
              contentStyle={{ backgroundColor: 'var(--chart-tooltip-bg)', border: 'none', boxShadow: 'var(--chart-tooltip-shadow)', borderRadius: '6px', fontSize: '12px' }}
              labelStyle={{ color: 'var(--chart-axis)' }}
            />
            <Legend wrapperStyle={{ fontSize: '11px' }} />
            <Line yAxisId="temp" type="monotone" dataKey="temp" stroke="#F59E0B" strokeWidth={2} dot={false} name={t('drying.temp')} />
            <Line yAxisId="humidity" type="monotone" dataKey="humidity" stroke="#3B82F6" strokeWidth={2} dot={false} name={humidityLabel} />
          </LineChart>
        </ResponsiveContainer>
      )}
    </div>
  )
}
