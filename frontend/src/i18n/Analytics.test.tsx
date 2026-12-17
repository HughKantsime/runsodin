import '../test/preloadLocales'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { cleanup, fireEvent, render, screen, waitFor, within } from '@testing-library/react'
import { MemoryRouter } from 'react-router-dom'
import { afterEach, expect, it, vi } from 'vitest'
import { DisplayCurrency } from '../contexts/DisplayCurrency'
import { I18nProvider } from '../contexts/I18nContext'
import { metricFormat } from '../pages/analytics/metricFormat'
import Analytics from '../pages/analytics/Analytics'
import PrintLog from '../pages/analytics/PrintLog'
import Utilization from '../pages/analytics/Utilization'
import { varianceText } from '../pages/analytics/CostPerPrint'
import analytics from '../test-fixtures/cert-E-ana-analytics.json'
import failures from '../test-fixtures/cert-E-ana-failures.json'
import stats from '../test-fixtures/cert-E-ana-stats-7.json'
import { translator } from './translate'

vi.mock('../api', () => ({ getEnergyRate: async () => ({ energy_cost_per_kwh: 0.1 }) }))
// Keep real chart series, axes and legends. Only the layout measurement needs a browser.
vi.mock('recharts', async original => {
  const actual = await original<typeof import('recharts')>()
  const React = await import('react')
  return { ...actual, ResponsiveContainer: ({ children, height }: any) => React.cloneElement(children, { width: 800, height }) }
})

afterEach(() => {
  cleanup()
  vi.restoreAllMocks()
  localStorage.removeItem('odin-locale')
})

for (const locale of ['de', 'ja'] as const) {
  const t = translator(locale)
  function mount(data: unknown, page: 'analytics' | 'log' | 'usage' = 'analytics') {
    localStorage.setItem('odin-locale', locale)
    const client = new QueryClient({ defaultOptions: { queries: { enabled: false, retry: false } } })
    if (page === 'log') client.setQueryData(['print-log', 1, '', '', ''], data)
    else if (page === 'usage') client.setQueryData(['stats', '30'], data)
    else {
      client.setQueryData(['analytics', 30], data)
      if ((data as typeof analytics).printer_stats.length) client.setQueryData(['failure-analytics', 30], failures)
    }
    return render(<QueryClientProvider client={client}><MemoryRouter>
      <DisplayCurrency.Provider value="EUR"><I18nProvider localOnly>
        {page === 'log' ? <PrintLog /> : page === 'usage' ? <Utilization /> : <Analytics />}
      </I18nProvider></DisplayCurrency.Provider>
    </MemoryRouter></QueryClientProvider>)
  }

  it(`formats numeric strings and leaves missing metrics unitless in ${locale}`, () => {
    const { number, percent, hours } = metricFormat(t)
    const text = locale === 'de' ? '1,20' : '1.20'
    expect(number('1.2', 2)).toBe(text)
    expect(hours('1.2', 2)).toBe(t('metrics.hours', { value: text }))
    expect(percent('1.2', 2)).toBe(text + (locale === 'de' ? '\u00a0%' : '%'))
    for (const value of [undefined, null, '', ' ', 'invalid', NaN, Infinity]) {
      for (const format of [number, percent, hours]) expect(format(value)).toBe(t('common.unknown'))
    }
  })

  it(`keeps the printer defaults for missing rates and average duration in ${locale}`, () => {
    mount({ ...analytics, printer_stats: [{ id: 1, name: 'Test printer', completed_jobs: 0 }] })
    const printer = within(screen.getByText('Test printer').parentElement!.parentElement!.parentElement!)
    expect(printer.getByText(locale === 'de' ? '100 %' : '100%')).toBeVisible()
    expect(printer.getByText(locale === 'de' ? '0 %' : '0%')).toBeVisible()
    expect(printer.getByText(t('metrics.average', { hours: 0 }))).toBeVisible()
    expect(printer.getByText(t('common.unknown'))).toBeVisible()
  })

  it(`renders empty Analytics sections in ${locale}`, async () => {
    mount({ summary: { total_jobs: 0, completed_jobs: 0, pending_jobs: 0, total_models: 0, total_print_hours: 0, total_revenue: 0 },
      printer_stats: [], top_by_hour: [], worst_performers: [], jobs_by_date: {} })
    expect(await screen.findByText(t('metrics.no_jobs'))).toBeVisible()
    expect(screen.getByText(t('metrics.no_printers'))).toBeVisible()
    expect(screen.getByText(t('metrics.no_cost'))).toBeVisible()
    expect(screen.getByText(t('metrics.no_timing'))).toBeVisible()
    expect(screen.getByText(t('metrics.no_models'))).toBeVisible()
  })

  it(`renders ${locale} series, dates and costs, separating unknown and zero`, async () => {
    mount({ ...analytics, summary: { ...analytics.summary, total_cost: null, projected_cost: 0, jobs_uncosted: 1 } })
    const card = (key: string) => within(screen.getByText(t(key), { selector: 'span.uppercase' }).parentElement!.parentElement!)
    expect(card('energy.cost').getByText(t('common.unknown'))).toBeVisible()
    expect(card('metrics.projected').getByText(locale === 'de' ? 'EUR 0,00' : 'EUR 0.00')).toBeVisible()
    expect(card('analytics.revenue').getByText(locale === 'de' ? 'EUR 31,00' : 'EUR 31.00')).toBeVisible()
    expect(screen.getAllByText('Shared model').length).toBeGreaterThan(0)
    expect(screen.getByRole('heading', { name: t('metrics.ranked') })).toBeVisible()
    expect(screen.getByRole('columnheader', { name: t('metrics.mtbf') })).toBeVisible()
    expect(screen.getByRole('heading', { name: t('metrics.hms') })).toBeVisible()
    expect(screen.getByText(t('failureReason.spaghetti_detached'))).toBeVisible()
    const chart = screen.getByRole('heading', { name: t('metrics.activity') }).parentElement!.parentElement!
    await waitFor(() => expect(within(chart).getByText(t('metrics.created'))).toBeInTheDocument())
    expect(within(chart).getByText(new Date(2026, 9, 11).toLocaleDateString(locale, { month: 'short', day: 'numeric' }))).toBeInTheDocument()
    expect(varianceText(0, t)).toBe(t('pieceCost.same'))
    expect(varianceText(null, t)).toBe('—')
    expect(varianceText(-2.5, t)).toContain(locale === 'de' ? '2,5' : '2.5')
  })

  it(`keeps raw print status filters and names in the ${locale} log`, () => {
    mount({ total: 2, items: [
      { id: 1, print_name: 'Unnamed print', status: 'failed', filament_used_grams: '1.2' },
      { id: 2, status: 'future_status', filament_used_grams: '' },
    ] }, 'log')
    expect(screen.getByRole('option', { name: t('jobs.failed') })).toHaveValue('failed')
    const table = within(screen.getByRole('table'))
    expect(table.getByText('Unnamed print')).toBeVisible()
    expect(table.getByText(t('common.unnamed_print'))).toBeVisible()
    expect(table.getByText(t('jobs.failed'))).toBeVisible()
    expect(table.getByText('future_status')).toBeVisible()
    expect(table.getByText(t('common.unknown'))).toBeVisible()
    expect(table.getByText(locale === 'de' ? '1,2g' : '1.2g')).toBeInTheDocument()
  })

  it(`formats utilization for ${locale} without changing exported numbers or headers`, async () => {
    const blobs: Blob[] = []
    vi.spyOn(URL, 'createObjectURL').mockImplementation(blob => { blobs.push(blob as Blob); return 'blob:usage' })
    vi.spyOn(URL, 'revokeObjectURL').mockImplementation(() => {})
    vi.spyOn(HTMLAnchorElement.prototype, 'click').mockImplementation(() => {})
    mount(stats, 'usage')
    expect(screen.getByRole('heading', { name: t('usageReport.title') })).toBeVisible()
    expect(screen.getByRole('table')).toHaveTextContent(locale === 'de' ? '2,4 %' : '2.4%')
    fireEvent.click(screen.getByRole('button', { name: t('auditLogs.export_csv') }))
    const csv = await new Promise<string>((resolve, reject) => {
      const reader = new FileReader()
      reader.onload = () => resolve(String(reader.result))
      reader.onerror = reject
      reader.readAsText(blobs[0])
    })
    expect(csv).toBe('Printer,Jobs,Hours,Utilization %,Success Rate %,Failed,Avg Job (hrs),did_not_complete,stopped\nP1S-09,2,4,2.4,100,0,2,0,0\nP1S-10,1,2,1.2,50,1,2,1,0')
  })
}
