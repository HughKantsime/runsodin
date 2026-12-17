import { metricFormat } from './metricFormat'
import { materialLabel } from '../../utils/shared'
import { failureLabel } from '../../components/jobs/jobUtils'
import { reasonLabel } from '../../components/jobs/PrintFailureForm'
import { useTranslation } from '../../contexts/I18nContext'
import { hasTimePrices, tariffQuery } from '../../api/energyTariff'
import { useMoney } from '../../contexts/DisplayCurrency'
import PageState from '../../components/ui/PageState'
import Table from '../../components/ui/Table'
import { useQuery } from '@tanstack/react-query'
import type { AnalyticsSummary } from '../../api/reporting'
import { analytics, printJobs } from '../../api'
import { useState } from 'react'
import {
  TrendingUp, TrendingDown, DollarSign, Clock, Printer,
  BarChart3, Target, Activity, CheckCircle, XCircle,
} from 'lucide-react'
import {
  AreaChart, Area, BarChart, Bar, XAxis, YAxis, CartesianGrid,
  Tooltip, ResponsiveContainer, Legend,
} from 'recharts'
import EnergyWidget from '../../components/reporting/EnergyWidget'
import CostPerPrint from './CostPerPrint'
import { PageHeader, StatCard, ProgressBar as SharedProgressBar, Button } from '../../components/ui'

const COLORS = ['#3B82F6', '#22C55E', '#F59E0B', '#EF4444', '#8B5CF6', '#06B6D4', '#EC4899', '#F97316']

// Unknown (null) money — a counted job has no price/cost — is shown as Unknown, never $0.00.

const CHART_TOOLTIP = { backgroundColor: 'var(--chart-tooltip-bg)', border: 'none', borderRadius: '6px', boxShadow: 'var(--chart-tooltip-shadow)', color: 'var(--brand-text-primary)' }

function JobsOverTimeChart({ data, days = 30 }: { data: Record<string, { created: number; completed: number }>; days?: number }) {
  const { t } = useTranslation()
  const { number } = metricFormat(t)
  const created = t('metrics.created')
  const completed = t('jobs.completed')
  if (!data || Object.keys(data).length === 0) {
    return (
      <div className="bg-[var(--brand-card-bg)] rounded-md border border-[var(--brand-card-border)] p-4">
        <h3 className="text-sm font-semibold text-[var(--brand-text-secondary)] mb-4">{t('metrics.activity')}</h3>
        <PageState kind="empty" className="text-center py-12 text-[var(--brand-text-muted)] text-sm">{t('metrics.no_jobs')}</PageState>
      </div>
    )
  }

  const chartData = Object.entries(data)
    .sort(([a], [b]) => a.localeCompare(b))
    .map(([date, counts]) => ({
      date: new Date(date + 'T00:00:00').toLocaleDateString(t.locale === 'en' ? 'en-US' : t.locale, { month: 'short', day: 'numeric' }),
      created: counts.created || 0,
      completed: counts.completed || 0,
    }))

  return (
    <div className="bg-[var(--brand-card-bg)] rounded-md border border-[var(--brand-card-border)] p-4">
      <div className="flex flex-wrap items-center justify-between mb-4">
        <h3 className="text-sm font-semibold text-[var(--brand-text-secondary)]">{t('metrics.activity')}</h3>
        <span className="text-xs text-[var(--brand-text-muted)]">{t('metrics.days', { days })}</span>
      </div>
      <ResponsiveContainer width="100%" height={220}>
        <AreaChart data={chartData}>
          <CartesianGrid strokeDasharray="3 3" stroke="#1A1D25" />
          <XAxis dataKey="date" tick={{ fill: '#3D4559', fontSize: 11 }} axisLine={{ stroke: '#374151' }} tickLine={false} />
          <YAxis tick={{ fill: '#3D4559', fontSize: 11 }} axisLine={false} tickLine={false} tickFormatter={v => number(v)} allowDecimals={false} />
          <Tooltip
            contentStyle={CHART_TOOLTIP}
            formatter={v => number(v)}
            labelStyle={{ color: '#6B7280', marginBottom: '4px' }}
          />
          <Legend wrapperStyle={{ fontSize: '11px', paddingTop: '8px' }} />
          <Area type="monotone" dataKey="created" stroke="#3B82F6" fill="#3B82F6" fillOpacity={0.1} strokeWidth={2} name={created} dot={false} />
          <Area type="monotone" dataKey="completed" stroke="#22C55E" fill="#22C55E" fillOpacity={0.1} strokeWidth={2} name={completed} dot={false} />
        </AreaChart>
      </ResponsiveContainer>
    </div>
  )
}

function PrinterUtilization({ data }) {
  const { t } = useTranslation()
  const { number, percent, countOf } = metricFormat(t)
  const sorted = [...data].sort((a, b) => (b.utilization_pct || 0) - (a.utilization_pct || 0))

  return (
    <div className="bg-[var(--brand-card-bg)] rounded-md border border-[var(--brand-card-border)] p-4">
      <h3 className="text-sm font-semibold text-[var(--brand-text-secondary)] mb-4">{t('metrics.utilization')}</h3>
      <div className="space-y-4">
        {sorted.map((printer) => {
          const pct = printer.utilization_pct || 0
          const barColor = pct >= 70 ? 'green' : pct >= 40 ? 'yellow' : 'red'
          const successRate = printer.success_rate ?? 100
          const successColor = successRate >= 95 ? 'text-green-400' : successRate >= 80 ? 'text-yellow-400' : 'text-red-400'
          return (
            <div key={printer.id}>
              <div className="flex items-center justify-between mb-1.5">
                <div className="flex items-center gap-2">
                  <span className="text-sm font-medium">{printer.name}</span>
                  <span className={`text-xs ${successColor}`}>
                    {percent(successRate)}
                  </span>
                </div>
                <span className="text-sm font-bold tabular-nums">{percent(pct)}</span>
              </div>
              <SharedProgressBar value={pct} color={barColor} size="md" />
              <div className="flex flex-wrap gap-x-3 gap-y-1 mt-1.5 text-xs text-[var(--brand-text-muted)]">
                <span>{t('metrics.jobs', countOf(printer.completed_jobs))}</span>
                <span>{number(printer.total_hours, undefined, hours => t('metrics.total', { hours }))}</span>
                <span>{number(printer.avg_job_hours ?? 0, undefined, hours => t('metrics.average', { hours }))}</span>
                {printer.did_not_complete_jobs > 0 && (
                  <span className="text-red-400 flex items-center gap-0.5">
                    <XCircle size={10} /><span title={t('metrics.split', { failed: number(printer.failed_jobs), stopped: number(printer.stopped_jobs) })}>{t('metrics.incomplete_count', { number: number(printer.did_not_complete_jobs) })}</span>
                  </span>
                )}
              </div>
            </div>
          )
        })}
        {data.length === 0 && (
          <PageState kind="empty" className="text-center text-[var(--brand-text-muted)] py-8 text-sm">{t('metrics.no_printers')}</PageState>
        )}
      </div>
    </div>
  )
}

function ModelRankings({ topData, worstData, jobCountData = [] }) {
  const { t, formatLocale } = useTranslation()
  const { hours, countOf } = metricFormat(t)
  const money = useMoney(formatLocale)
  const RankRow = ({ item, index, isWorst }: { item: { name: string; value_per_hour?: number; value_per_bed?: number; build_time_hours?: number }; index: number; isWorst?: boolean }) => {
    const medalColors = isWorst
      ? ['bg-red-900/50 text-red-300', 'bg-red-900/30 text-red-400', 'bg-red-900/20 text-red-500']
      : ['bg-amber-900/50 text-amber-300', 'bg-amber-900/30 text-amber-400', 'bg-[var(--brand-input-bg)] text-[var(--brand-text-secondary)]']

    return (
      <div className="flex items-center gap-3 py-2.5 border-b border-[var(--brand-card-border)]/50 last:border-0">
        <span className={`w-6 h-6 rounded-full flex items-center justify-center text-xs font-bold shrink-0 ${medalColors[Math.min(index, 2)]}`}>
          {index + 1}
        </span>
        <span className="text-sm flex-1 truncate">{item.name}</span>
        <div className="text-right shrink-0">
          <div className={`font-semibold text-sm tabular-nums ${isWorst ? 'text-red-400' : 'text-green-400'}`}>
            {t('metrics.hourly', { amount: money(item.value_per_hour, '—', 2) })}
          </div>
          <div className="text-xs text-[var(--brand-text-muted)] tabular-nums">
            {t('metrics.bed', { amount: money(item.value_per_bed, '—'), time: hours(item.build_time_hours) })}
          </div>
        </div>
      </div>
    )
  }

  return (
    <div className="grid grid-cols-1 md:grid-cols-2 gap-4">
      <div className="bg-[var(--brand-card-bg)] rounded-md border border-[var(--brand-card-border)] p-4">
        <h3 className="text-sm font-semibold text-[var(--brand-text-secondary)] mb-3">{t('metrics.most_printed')}</h3>
        {jobCountData.map((item, index) => (
          <div key={item.id} className="flex gap-3 items-center py-2.5 border-b border-[var(--brand-card-border)]/50 last:border-0">
            <span className="text-sm text-[var(--brand-text-muted)]">{index + 1}</span>
            <span className="text-sm flex-1 truncate">{item.name}</span>
            <span className="text-sm tabular-nums">{t('metrics.completed', countOf(item.job_count))}</span>
          </div>
        ))}
        {jobCountData.length === 0 && <p className="text-sm text-[var(--brand-text-muted)] py-6 text-center">{t('metrics.no_models')}</p>}
      </div>
      <div className="bg-[var(--brand-card-bg)] rounded-md border border-[var(--brand-card-border)] p-4">
        <div className="flex items-center gap-2 mb-3">
          <TrendingUp size={16} className="text-green-400" />
          <h3 className="text-sm font-semibold text-[var(--brand-text-secondary)]">{t('metrics.best')}</h3>
          <span className="text-xs text-[var(--brand-text-muted)]">{t('metrics.per_hour')}</span>
        </div>
        <div>
          {topData.map((item, i) => <RankRow key={item.id} item={item} index={i} />)}
          {topData.length === 0 && <PageState kind="empty" className="text-center text-[var(--brand-text-muted)] py-6 text-sm">{t('metrics.empty')}</PageState>}
        </div>
      </div>
      <div className="bg-[var(--brand-card-bg)] rounded-md border border-[var(--brand-card-border)] p-4">
        <div className="flex items-center gap-2 mb-3">
          <TrendingDown size={16} className="text-red-400" />
          <h3 className="text-sm font-semibold text-[var(--brand-text-secondary)]">{t('metrics.worst')}</h3>
          <span className="text-xs text-[var(--brand-text-muted)]">{t('metrics.per_hour')}</span>
        </div>
        <div>
          {worstData.map((item, i) => <RankRow key={item.id} item={item} index={i} isWorst />)}
          {worstData.length === 0 && <PageState kind="empty" className="text-center text-[var(--brand-text-muted)] py-6 text-sm">{t('metrics.empty')}</PageState>}
        </div>
      </div>
    </div>
  )
}

function FleetOverview({ summary }) {
  const { t } = useTranslation()
  const { number, percent } = metricFormat(t)
  const stats = [
    { label: t('metrics.total_jobs'), value: summary.total_jobs, color: 'text-[var(--brand-text-primary)]' },
    { label: t('jobs.completed'), value: summary.completed_jobs, color: 'text-green-400', icon: CheckCircle },
    { label: t('jobs.pending'), value: summary.pending_jobs, color: 'text-yellow-400', icon: Clock },
    { label: t('nav.models'), value: summary.total_models, color: 'text-blue-400', icon: BarChart3 },
  ]

  const completionRate = summary.total_jobs > 0
    ? ((summary.completed_jobs / summary.total_jobs) * 100).toFixed(0)
    : 0

  return (
    <div className="bg-[var(--brand-card-bg)] rounded-md border border-[var(--brand-card-border)] p-4">
      <div className="flex flex-wrap items-center justify-between mb-4">
        <h3 className="text-sm font-semibold text-[var(--brand-text-secondary)]">{t('metrics.overview')}</h3>
        <div className="flex items-center gap-1.5 text-xs">
          <div className="w-2 h-2 rounded-full bg-green-400" />
          <span className="text-[var(--brand-text-muted)]">{t('metrics.completion', { rate: percent(Number(completionRate)) })}</span>
        </div>
      </div>
      <div className="grid grid-cols-2 md:grid-cols-4 gap-3">
        {stats.map((s, index) => (
          <div key={index} className="text-center p-3 rounded-md bg-[var(--brand-input-bg)]/40">
            <div className={`text-xl md:text-2xl font-bold font-display tabular-nums ${s.color}`}>{number(s.value)}</div>
            <div className="text-xs text-[var(--brand-text-muted)] mt-0.5">{s.label}</div>
          </div>
        ))}
      </div>
    </div>
  )
}


function CostRevenueChart({ data, days = 30 }) {
  const { t, formatLocale } = useTranslation()
  const money = useMoney(formatLocale)
  const revenueLabel = t('analytics.revenue')
  const costLabel = t('models.cost')
  const knownDailyMoney = (row: unknown): row is { revenue: number; cost: number } =>
    typeof row === 'object' && row !== null && 'revenue' in row && 'cost' in row
    && typeof row.revenue === 'number' && Number.isFinite(row.revenue)
    && typeof row.cost === 'number' && Number.isFinite(row.cost)
    && Number.isFinite(row.revenue - row.cost)
  const dailyMoneyUnavailable = data && Object.values(data).some(row => !knownDailyMoney(row))
  const chartData = data ? Object.entries(data)
    .sort(([a], [b]) => a.localeCompare(b))
    .flatMap(([date, counts]) => {
      if (!knownDailyMoney(counts)) return []
      const profit = counts.revenue - counts.cost
      if (!Number.isFinite(profit)) return []
      return [{
        date: new Date(date + 'T00:00:00').toLocaleDateString(t.locale === 'en' ? 'en-US' : t.locale, { month: 'short', day: 'numeric' }),
        revenue: counts.revenue,
        cost: counts.cost,
        profit,
      }]
    }) : []

  return (
    <div className="bg-[var(--brand-card-bg)] rounded-md border border-[var(--brand-card-border)] p-4">
      <div className="flex flex-wrap items-center justify-between mb-4">
        <h3 className="text-sm font-semibold text-[var(--brand-text-secondary)]">{t('metrics.revenue_cost')}</h3>
        <span className="text-xs text-[var(--brand-text-muted)]">{t('metrics.days', { days })}</span>
      </div>
      {dailyMoneyUnavailable && chartData.length > 0 && <p>{t('metrics.daily_partial')}</p>}
      {chartData.length > 0 ? (
        <ResponsiveContainer width="100%" height={220}>
          <BarChart data={chartData}>
            <CartesianGrid strokeDasharray="3 3" stroke="#1A1D25" />
            <XAxis dataKey="date" tick={{ fill: '#3D4559', fontSize: 11 }} axisLine={{ stroke: '#374151' }} tickLine={false} />
            <YAxis tick={{ fill: '#3D4559', fontSize: 11 }} axisLine={false} tickLine={false} tickFormatter={(v) => money(v)} />
            <Tooltip
              contentStyle={CHART_TOOLTIP}
              formatter={(value) => [money(value), undefined]}
            />
            <Legend wrapperStyle={{ fontSize: '11px', paddingTop: '8px' }} />
            <Bar dataKey="revenue" fill="#22C55E" name={revenueLabel} radius={[3, 3, 0, 0]} />
            <Bar dataKey="cost" fill="#EF4444" name={costLabel} radius={[3, 3, 0, 0]} />
          </BarChart>
        </ResponsiveContainer>
      ) : (
        <div className="text-center py-12 text-[var(--brand-text-muted)] text-sm">{dailyMoneyUnavailable ? t('metrics.daily_missing') : t('metrics.no_cost')}</div>
      )}
    </div>
  )
}

function FailureRateByPrinterChart({ data }) {
  const { t } = useTranslation()
  const { percent, number } = metricFormat(t)
  if (!data?.by_printer?.length) return null
  const completed = t('jobs.completed')
  const incomplete = t('metrics.incomplete')
  const chartData = data.by_printer.map(p => ({
    name: p.name,
    completed: p.completed,
    did_not_complete: p.did_not_complete,
  }))
  return (
    <div className="bg-[var(--brand-card-bg)] rounded-md border border-[var(--brand-card-border)] p-4">
      <div className="flex flex-wrap items-center justify-between mb-4">
        <h3 className="text-sm font-semibold text-[var(--brand-text-secondary)]">{t('metrics.results')}</h3>
        <span className="text-xs text-[var(--brand-text-muted)]">{t('metrics.fleet_rate', { rate: percent(data.overall_success_rate) })}</span>
      </div>
      <ResponsiveContainer width="100%" height={220}>
        <BarChart data={chartData} barCategoryGap="20%">
          <CartesianGrid strokeDasharray="3 3" stroke="#1A1D25" />
          <XAxis dataKey="name" tick={{ fill: '#3D4559', fontSize: 11 }} axisLine={false} tickLine={false} />
          <YAxis tick={{ fill: '#3D4559', fontSize: 11 }} axisLine={false} tickLine={false} tickFormatter={v => number(v)} />
          <Tooltip contentStyle={CHART_TOOLTIP} formatter={v => number(v)} />
          <Legend wrapperStyle={{ fontSize: '11px', paddingTop: '8px' }} />
          <Bar dataKey="completed" stackId="a" fill="#22C55E" name={completed} radius={[0, 0, 0, 0]} />
          <Bar dataKey="did_not_complete" stackId="a" fill="#EF4444" name={incomplete} radius={[3, 3, 0, 0]} />
        </BarChart>
      </ResponsiveContainer>
    </div>
  )
}

function TopFailureReasons({ data }) {
  const { t } = useTranslation()
  const { number } = metricFormat(t)
  function reasonText(reason: string) {
    if (reason === 'stopped') return t('metrics.stopped')
    if (reason === 'unspecified') return t('metrics.unspecified')
    if (t.locale === 'en') return reason.replace(/_/g, ' ')
    return reasonLabel(reason, t) ?? failureLabel(reason, t)
  }
  if (!data?.top_failure_reasons?.length) return null
  return (
    <div className="bg-[var(--brand-card-bg)] rounded-md border border-[var(--brand-card-border)] p-4">
      <h3 className="text-sm font-semibold text-[var(--brand-text-secondary)] mb-4">{t('metrics.reasons')}</h3>
      <div className="space-y-2">
        {data.top_failure_reasons.map((r, i) => {
          const maxCount = data.top_failure_reasons[0]?.count || 1
          return (
            <div key={i} className="flex items-center gap-3">
              <span className="text-sm text-[var(--brand-text-muted)] w-32 truncate capitalize">{reasonText(r.reason)}</span>
              <div className="flex-1">
                <SharedProgressBar value={(r.count / maxCount) * 100} color="red" size="md" />
              </div>
              <span className="text-sm text-[var(--brand-text-muted)] w-8 text-right">{number(r.count)}</span>
            </div>
          )
        })}
      </div>
    </div>
  )
}

function FailureBreakdownTable({ title, rows, label }) {
  const { t } = useTranslation()
  const { number, percent } = metricFormat(t)
  if (!rows?.length) return null
  // Rank by did-not-complete count, then by its share of ended jobs.
  const ranked = [...rows].sort((a, b) => (b.did_not_complete - a.did_not_complete) || ((b.did_not_complete / Math.max(1, b.did_not_complete + b.completed)) - (a.did_not_complete / Math.max(1, a.did_not_complete + a.completed))))
  return (
    <div className="bg-[var(--brand-card-bg)] rounded-md border border-[var(--brand-card-border)] p-4">
      <h3 className="text-sm font-semibold text-[var(--brand-text-secondary)] mb-4">{title}</h3>
      <Table className="w-full text-sm">
        <thead>
          <tr className="text-xs text-[var(--brand-text-muted)] text-left">
            <th scope="col" className="pb-2 font-medium">{label}</th>
            <th scope="col" className="pb-2 font-medium text-right">{t('jobs.completed')}</th>
            <th scope="col" className="pb-2 font-medium text-right">{t('metrics.incomplete')}</th>
            <th scope="col" className="pb-2 font-medium text-right">{t('metrics.incomplete_rate')}</th>
          </tr>
        </thead>
        <tbody>
          {ranked.map((r, i) => {
            const total = r.completed + r.did_not_complete
            const rate = total ? Math.round((r.did_not_complete / total) * 1000) / 10 : 0
            return (
              <tr key={i} className="border-t border-[var(--brand-card-border)]">
                <td className="py-1.5 text-[var(--brand-text-primary)] truncate max-w-[12rem]">{r.name ?? (r.type === 'unknown' ? (t.locale === 'en' ? r.type : t('common.unknown')) : materialLabel(r.type))}</td>
                <td className="py-1.5 text-right font-mono text-[var(--brand-text-muted)]">{number(r.completed)}</td>
                <td className="py-1.5 text-right font-mono text-red-400">{number(r.did_not_complete)}<span className="block text-xs text-[var(--brand-text-muted)]">{t('metrics.split', { failed: number(r.failed), stopped: number(r.stopped) })}</span></td>
                <td className="py-1.5 text-right font-mono text-[var(--brand-text-muted)]">{percent(rate)}</td>
              </tr>
            )
          })}
        </tbody>
      </Table>
    </div>
  )
}

function PrinterReliability({ data }) {
  const { t } = useTranslation()
  const { hours, number, percent } = metricFormat(t)
  if (!data?.by_printer?.length) return null
  const ranked = [...data.by_printer].sort((a, b) => b.did_not_complete - a.did_not_complete)
  return (
    <div className="bg-[var(--brand-card-bg)] rounded-md border border-[var(--brand-card-border)] p-4">
      <h3 className="text-sm font-semibold text-[var(--brand-text-secondary)] mb-4">{t('metrics.ranked')}</h3>
      <Table className="w-full text-sm">
        <thead>
          <tr className="text-xs text-[var(--brand-text-muted)] text-left">
            <th scope="col" className="pb-2 font-medium">{t('common.printer')}</th>
            <th scope="col" className="pb-2 font-medium text-right">{t('metrics.incomplete')}</th>
            <th scope="col" className="pb-2 font-medium text-right">{t('metrics.success')}</th>
            <th scope="col" className="pb-2 font-medium text-right">{t('metrics.mtbf')}</th>
          </tr>
        </thead>
        <tbody>
          {ranked.map((p, i) => (
            <tr key={i} className="border-t border-[var(--brand-card-border)]">
              <td className="py-1.5 text-[var(--brand-text-primary)]">{p.name}</td>
              <td className="py-1.5 text-right font-mono text-red-400">{number(p.did_not_complete)}<span className="block text-xs text-[var(--brand-text-muted)]">{t('metrics.split', { failed: number(p.failed), stopped: number(p.stopped) })}</span></td>
              <td className="py-1.5 text-right font-mono text-[var(--brand-text-muted)]">{percent(p.success_rate)}</td>
              <td className="py-1.5 text-right font-mono text-[var(--brand-text-muted)]">{p.mtbf_hours != null ? hours(p.mtbf_hours) : '—'}</td>
            </tr>
          ))}
        </tbody>
      </Table>
    </div>
  )
}

function HmsErrorFrequency({ data }) {
  const { t } = useTranslation()
  const { number } = metricFormat(t)
  if (!data?.hms_errors?.length) return null
  return (
    <div className="bg-[var(--brand-card-bg)] rounded-md border border-[var(--brand-card-border)] p-4">
      <h3 className="text-sm font-semibold text-[var(--brand-text-secondary)] mb-4">{t('metrics.hms')}</h3>
      <div className="space-y-2">
        {data.hms_errors.map((e, i) => (
          <div key={i} className="flex items-center gap-3 text-sm">
            <span className="font-mono text-[var(--brand-text-secondary)]">{e.code}</span>
            <span className="flex-1 truncate text-[var(--brand-text-muted)]">{e.message}</span>
            <span className="font-mono text-[var(--brand-text-muted)]">{number(e.count)}</span>
          </div>
        ))}
      </div>
    </div>
  )
}

export function TimeAccuracyChart({ data }) {
  const { t } = useTranslation()
  const { hours, percent, countOf } = metricFormat(t)
  const schedule = t('metrics.schedule')
  const actual = t('metrics.actual')
  const excluded = countOf(data?.jobs_with_unknown_estimate ?? 0)
  if (!data || data.by_printer?.length === 0) {
    return (
      <div className="bg-[var(--brand-card-bg)] rounded-md border border-[var(--brand-card-border)] p-4">
        <h3 className="text-sm font-semibold text-[var(--brand-text-secondary)] mb-4">{t('metrics.timing')}</h3>
        <div className="text-center py-12 text-[var(--brand-text-muted)] text-sm">{t('metrics.no_timing')}</div>
        <p className="text-xs text-[var(--brand-text-muted)]">{t('metrics.excluded', excluded)}</p>
      </div>
    )
  }

  const chartData = data.by_printer.map(p => ({
    name: p.name,
    estimated: p.estimated_hours,
    actual: p.actual_hours,
  }))

  return (
    <div className="bg-[var(--brand-card-bg)] rounded-md border border-[var(--brand-card-border)] p-4">
      <div className="flex flex-wrap items-center justify-between mb-4">
        <h3 className="text-sm font-semibold text-[var(--brand-text-secondary)]">{t('metrics.timing')}</h3>
        <span className="text-xs text-[var(--brand-text-muted)]">{t('metrics.agreement', { rate: percent(data.avg_accuracy_pct), jobs: t('metrics.jobs', countOf(data.total_jobs)) })}</span>
      </div>
      <p className="text-xs text-[var(--brand-text-muted)] mb-3">{t('metrics.retained', excluded)}</p>
      <ResponsiveContainer width="100%" height={220}>
        <BarChart data={chartData} barCategoryGap="20%">
          <CartesianGrid strokeDasharray="3 3" stroke="#1A1D25" />
          <XAxis dataKey="name" tick={{ fill: '#3D4559', fontSize: 11 }} axisLine={false} tickLine={false} />
          <YAxis tick={{ fill: '#3D4559', fontSize: 11 }} axisLine={false} tickLine={false} tickFormatter={(v) => hours(v)} />
          <Tooltip
            contentStyle={CHART_TOOLTIP}
            formatter={(value) => [hours(value, 1), undefined]}
          />
          <Legend wrapperStyle={{ fontSize: '11px', paddingTop: '8px' }} />
          <Bar dataKey="estimated" fill="#3B82F6" name={schedule} radius={[3, 3, 0, 0]} />
          <Bar dataKey="actual" fill="#22C55E" name={actual} radius={[3, 3, 0, 0]} />
        </BarChart>
      </ResponsiveContainer>
    </div>
  )
}

const DATE_RANGES = [7, 14, 30, 90]

export default function Analytics() {
  const { t, formatLocale } = useTranslation()
  const { number, percent, countOf } = metricFormat(t)
  const { data: tariff } = useQuery(tariffQuery)
  const money = useMoney(formatLocale)
  const [days, setDays] = useState(30)

  const { data, isLoading, error } = useQuery({
    queryKey: ['analytics', days],
    queryFn: () => analytics.get(days),
  })
  const { data: timeAccuracy, isLoading: timeAccuracyLoading } = useQuery({
    queryKey: ['time-accuracy', days],
    queryFn: () => analytics.timeAccuracy(days),
  })
  const { data: failureData, isLoading: failureLoading } = useQuery({
    queryKey: ['failure-analytics', days],
    queryFn: () => analytics.failures(days),
  })
  const { data: energyJobs, isLoading: energyLoading } = useQuery({
    queryKey: ['energy-jobs'],
    queryFn: () => printJobs.list({ limit: 200 }).catch(() => [])
  })
  if (isLoading) {
    return (
      <div className="space-y-6">
        <div className="animate-pulse space-y-4">
          <div className="h-8 bg-[var(--brand-input-bg)] rounded-md w-48"></div>
          <div className="grid grid-cols-2 md:grid-cols-4 gap-3">
            {[...Array(4)].map((_, i) => (
              <div key={i} className="h-24 bg-[var(--brand-input-bg)]/50 rounded-md"></div>
            ))}
          </div>
          <div className="h-64 bg-[var(--brand-input-bg)]/50 rounded-md"></div>
        </div>
      </div>
    )
  }

  if (error) {
    return (
      <div className="space-y-6">
        <div className="bg-red-900/30 border border-red-800 rounded-md p-4 text-red-300 text-sm">
          {t('metrics.error', { message: error.message })}
        </div>
      </div>
    )
  }

  const { top_by_hour, worst_performers, printer_stats, jobs_by_date } = data
  // Money totals are null when a counted job has no price/cost (rendered as Unknown).
  const summary = data.summary as AnalyticsSummary

  return (
    <div className="p-4 md:p-6 space-y-6 [overflow-wrap:anywhere]">
      {/* Header */}
      <PageHeader icon={BarChart3} title={t('analytics.title')} subtitle={t('metrics.subtitle')}>
        <select aria-label={t('metrics.range')}
          value={days}
          onChange={e => setDays(Number(e.target.value))}
          className="bg-[var(--brand-card-bg)] border border-[var(--brand-card-border)] rounded-md px-3 py-1.5 text-sm text-[var(--brand-text-secondary)]"
        >
          {DATE_RANGES.map(range => (
            <option key={range} value={range}>{t('metrics.short_range', { days: range })}</option>
          ))}
        </select>
      </PageHeader>

      {/* Hero Stats */}
      <div className="grid grid-cols-2 lg:grid-cols-4 gap-3">
        <StatCard
          label={t('analytics.revenue')}
          value={money(summary.total_revenue, t('common.unknown'))}
          subtitle={t('metrics.completed', countOf(summary.completed_jobs)) + (summary.jobs_unpriced ? t('metrics.unpriced', { number: number(summary.jobs_unpriced) }) : '')}
          icon={DollarSign}
          color="green"
        />
        <StatCard
          label={t('metrics.pipeline')}
          value={money(summary.projected_revenue, t('common.unknown'))}
          subtitle={t('metrics.pending', countOf(summary.pending_jobs)) + (summary.pending_unpriced ? t('metrics.unpriced', { number: number(summary.pending_unpriced) }) : '')}
          icon={Target}
          color="amber"
        />
        <StatCard
          label={t('metrics.average_value')}
          value={money(summary.avg_value_per_hour, t('common.unknown'), 2)}
          subtitle={t('metrics.all_models')}
          icon={TrendingUp}
          color="blue"
        />
        <StatCard
          label={t('analytics.print_hours')}
          value={number(summary.total_print_hours)}
          subtitle={t('metrics.models', countOf(summary.total_models))}
          icon={Clock}
          color="purple"
        />
      </div>

      {/* Margin Stats (only show if we have cost data) */}
      {(summary.total_cost === null || summary.total_cost > 0 || summary.total_margin > 0) && (
        <div className="grid grid-cols-2 lg:grid-cols-4 gap-3">
          <StatCard
            label={t('energy.cost')}
            value={money(summary.total_cost, t('common.unknown'))}
            subtitle={summary.jobs_uncosted ? t('metrics.uncosted', countOf(summary.jobs_uncosted)) : t('metrics.materials')}
            icon={DollarSign}
            color="red"
          />
          <StatCard
            label={t('metrics.net')}
            value={money(summary.total_margin, t('common.unknown'))}
            subtitle={summary.margin_percent === null || summary.margin_percent === undefined ? t('metrics.unknown_margin') : t('metrics.margin', { rate: percent(summary.margin_percent, 1) })}
            icon={TrendingUp}
            color="green"
          />
          <StatCard
            label={t('metrics.projected')}
            value={money(summary.projected_cost, t('common.unknown'))}
            subtitle={t('metrics.queue')}
            icon={Target}
            color="red"
          />
          <StatCard
            label={t('metrics.tracked')}
            value={`${number(summary.jobs_with_cost_data || 0)}/${number(summary.completed_jobs)}`}
            subtitle={t('metrics.with_cost')}
            icon={Activity}
            color="blue"
          />
        </div>
      )}

      {/* Charts Row */}
      <div className="grid grid-cols-1 lg:grid-cols-3 gap-4">
        <JobsOverTimeChart data={jobs_by_date} days={days} />
        <CostRevenueChart data={jobs_by_date} days={days} />
        <FleetOverview summary={summary} />
      </div>

      {/* Rankings */}
      <ModelRankings topData={top_by_hour} worstData={worst_performers} jobCountData={data.top_by_jobs || []} />

      {/* Failure Analytics */}
      {failureLoading ? (
        <div className="bg-[var(--brand-card-bg)] rounded-md border border-[var(--brand-card-border)] p-4 animate-pulse">
          <div className="h-6 bg-[var(--brand-input-bg)] rounded w-48 mb-4"></div>
          <div className="h-48 bg-[var(--brand-input-bg)]/50 rounded"></div>
        </div>
      ) : failureData && failureData.total_did_not_complete > 0 && (
        <>
          <div className="grid grid-cols-1 lg:grid-cols-2 gap-4">
            <FailureRateByPrinterChart data={failureData} />
            <TopFailureReasons data={failureData} />
          </div>
          <div className="grid grid-cols-1 lg:grid-cols-3 gap-4">
            <PrinterReliability data={failureData} />
            <FailureBreakdownTable title={t('metrics.by_model')} rows={failureData.by_model} label={t('auditLogs.model')} />
            <FailureBreakdownTable title={t('metrics.by_filament')} rows={failureData.by_filament} label={t('slot.filament')} />
          </div>
          <HmsErrorFrequency data={failureData} />
        </>
      )}

      <CostPerPrint days={days} />

      {/* Bottom Row */}
      <div className="grid grid-cols-1 lg:grid-cols-3 gap-4">
        <PrinterUtilization data={printer_stats} />
        {timeAccuracyLoading ? (
          <div className="bg-[var(--brand-card-bg)] rounded-md border border-[var(--brand-card-border)] p-4 animate-pulse">
            <div className="h-6 bg-[var(--brand-input-bg)] rounded w-48 mb-4"></div>
            <div className="h-48 bg-[var(--brand-input-bg)]/50 rounded"></div>
          </div>
        ) : (
          <TimeAccuracyChart data={timeAccuracy} />
        )}
        <EnergyWidget jobs={energyJobs || []} timePrices={hasTimePrices(tariff)} />
      </div>
    </div>
  )
}
