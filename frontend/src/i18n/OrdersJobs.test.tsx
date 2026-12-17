import '../test/preloadLocales'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { cleanup, fireEvent, render, screen, within } from '@testing-library/react'
import { MemoryRouter } from 'react-router-dom'
import { afterEach, expect, it, vi } from 'vitest'
import { I18nProvider } from '../contexts/I18nContext'
import Jobs from '../pages/jobs/Jobs'
import Orders from '../pages/orders/Orders'
import TimelineJobDetail from '../components/jobs/TimelineJobDetail'
import ManualRun from '../components/jobs/ManualRun'
import CompletionSummary from '../components/jobs/CompletionSummary'
import ShippingPreparation from '../components/orders/ShippingPreparation'
import type { ShowFacts } from '../api/showFulfillment'
import { jobStatusLabel } from '../components/jobs/jobUtils'
import { orderStatusLabel } from '../utils/orderLabels'
import { jobs, orders, products, printers } from '../api'
import type { Job, Order, OrderSummary, Product } from '../types'
import { translator } from './translate'

vi.mock('../permissions', () => ({ canDo: (action: string) => !action.startsWith('jobs.') || action === 'jobs.start' || action === 'jobs.cancel', getCurrentUser: () => ({ role: 'viewer' }) }))
vi.mock('../api', async original => ({ ...await original<object>(), fetchAPI: vi.fn(async () => ({})) }))
vi.mock('../LicenseContext', () => ({ useLicense: () => ({ hasFeature: () => false }) }))

const created_at = '2026-01-10T10:00:00Z'
const summary: OrderSummary = {
  id: 7, order_number: 'AB-{value}', status: 'pending', item_count: 2, platform: 'direct',
  customer_name: null, revenue: null, order_date: null, created_at, fulfilled: false, has_show_fulfillment: false,
  estimated_cogs: null, estimated_profit: null, estimated_margin_percent: null,
}
const order: Order = {
  ...summary, created_at, updated_at: created_at, customer_email: null, notes: null, platform_fees: null, payment_fees: null,
  shipping_charged: null, shipping_cost: null, labor_minutes: null, shipped_date: null, tracking_number: null,
  total_items: 2, fulfilled_items: 0, estimated_cost: null, actual_cost: null, profit: null, margin_percent: null,
  jobs_total: 0, jobs_complete: 0,
  items: ['Bracket', 'Adapter'].map((product_name, index) => ({
    id: index + 2, order_id: 7, product_id: index + 2, quantity: index + 3, product_name, fulfilled_quantity: 0,
    unit_price: null, created_at, product_sku: null, subtotal: null, is_fulfilled: false,
  })),
}
let client: QueryClient
function mount(locale: 'de' | 'ja' | 'es' | 'it', children = <Orders />, path = '/orders') {
  localStorage.setItem('odin-locale', locale)
  vi.spyOn(orders, 'list').mockResolvedValue([summary])
  vi.spyOn(orders, 'get').mockResolvedValue(order)
  vi.spyOn(orders, 'measuredCosts').mockRejectedValue(new Error('Denied'))
  vi.spyOn(products, 'list').mockResolvedValue([{ id: 3, name: 'Adapter' } as Product])
  vi.spyOn(printers, 'list').mockResolvedValue([])
  client = new QueryClient({ defaultOptions: { queries: { enabled: false, retry: false } } })
  if (path === '/jobs') {
    const printer = { id: 9, name: 'P-9', is_active: true }
    const job = { id: 4, printer_id: 9, printer, item_name: 'Bracket', status: 'scheduled', priority: 3 }
    client.setQueryData(['printers'], [printer])
    client.setQueryData(['jobs', 'list', '', null, '', '', false], { pages: [{ items: [job], total: 1 }], pageParams: [0] })
  }
  render(<QueryClientProvider client={client}><MemoryRouter initialEntries={[path]}>
    <I18nProvider>{children}</I18nProvider>
  </MemoryRouter></QueryClientProvider>)
  return translator(locale)
}

afterEach(() => {
  cleanup()
  client.clear()
  localStorage.removeItem('odin-locale')
  vi.restoreAllMocks()
})

for (const locale of ['es', 'it'] as const) {
  it(`distinguishes going back from cancelling the job in ${locale}`, () => {
    const cancel = vi.spyOn(jobs, 'cancel').mockRejectedValue(new Error('Unexpected cancellation'))
    const t = mount(locale, <Jobs />, '/jobs')
    fireEvent.click(screen.getAllByLabelText(t('jobs.cancel'))[0])
    const dialog = within(screen.getByRole('alertdialog'))
    expect(dialog.getByRole('button', { name: t('jobs.cancel_title') })).toBeVisible()
    fireEvent.click(dialog.getByRole('button', { name: t('common.back') }))
    expect(screen.queryByRole('alertdialog')).toBeNull()
    expect(cancel).not.toHaveBeenCalled()
  })

  it(`dismisses ${locale} order cancellation without changing the order`, async () => {
    const t = mount(locale)
    const update = vi.spyOn(orders, 'update').mockResolvedValue(order)
    fireEvent.click((await screen.findAllByTitle(t('order.cancel_order')))[0])
    const dialog = within(screen.getByRole('alertdialog'))
    fireEvent.click(dialog.getByRole('button', { name: t('common.back') }))
    expect(screen.queryByRole('alertdialog')).toBeNull()
    expect(update).not.toHaveBeenCalled()
  })
}

it('localizes both occurrences of a recipe state and keeps notes, codes and the printer message intact', () => {
  const t = mount('ja', <CompletionSummary summary={{
    job_id: 3, job_name: 'Mini', printer_id: null, printer: 'P-9', actual_print_seconds: null,
    recipe_state: 'Recipe ambiguous', product: [], expected_outputs: [],
    maintenance: { state: 'hold', note: 'Note_{id}' }, health: 'attention required',
    health_events: [{ kind: 'gate_refused', code: 'NEW_CODE' }], bed_line: 'Check P-9.',
    inspection_available: false, inspection_unavailable_reason: 'Recipe ambiguous', square_projection: [],
  }} />)
  fireEvent.click(screen.getByText(t('summary.title', { id: 3 })))
  expect(screen.getByText(t('summary.ambiguous'))).toBeVisible()
  expect(screen.getByText(t('summary.unavailable', { reason: t('summary.ambiguous') }))).toBeVisible()
  expect(screen.getByText(t('summary.maintenance', { state: t('summary.hold'), note: 'Note_{id}' }))).toBeVisible()
  expect(screen.getByText(t('summary.health', { health: t('summary.attention') }))).toBeVisible()
  expect(screen.getByText(t('jobEvent.gate_refused') + ' · NEW_CODE')).toBeVisible()
  expect(screen.getByText('Check P-9.')).toBeVisible()
})

it.each([['manually_reviewed', 'manuell geprüft'], ['NEW_phase-2', 'NEW_phase-2']])('shows shipping state %s', (state, label) => {
  const facts = { order_id: 1, revision: 'r1', shipping: { state, quote: null, carrier_verified: false } } as ShowFacts
  const t = mount('de', <ShippingPreparation facts={facts} onSaved={() => {}} />)
  expect(screen.getByText(t('shipping.saved_shipping_preparation_manual_quote', { value: label }))).toBeInTheDocument()
})

for (const locale of ['de', 'ja'] as const) {
  it(`shows ${locale} order details and preserves both product names`, async () => {
    const t = mount(locale)
    fireEvent.click((await screen.findAllByTitle(t('order.view_details')))[0])
    const details = await screen.findByRole('dialog', { name: t('order.title', { value: 'AB-{value}' }) })
    expect(within(details).getByText(t('order.items'))).toBeVisible()
    expect(details).toHaveTextContent('3x Bracket')
    expect(details).toHaveTextContent('4x Adapter')
    expect(details).toHaveTextContent(t('orders.pending'))
  })

  it(`adds a line in the ${locale} order form and keeps the platform value`, async () => {
    const t = mount(locale)
    await screen.findAllByTitle(t('order.view_details'))
    fireEvent.click(screen.getByText(t('orders.new')))
    const form = within(screen.getByRole('dialog'))
    expect(form.getByText(t('order.line_items'))).toBeVisible()
    fireEvent.click(form.getByText(t('order.add_item')))
    expect(form.getByPlaceholderText(t('order.qty'))).toBeVisible()
    expect(form.getByText(t('order.direct'))).toHaveValue('direct')
    expect(form.getByText(t('order.create_order'))).toBeVisible()
  })

  it(`confirms in ${locale} before sending the stored cancellation status`, async () => {
    const t = mount(locale)
    const update = vi.spyOn(orders, 'update').mockResolvedValue(order)
    fireEvent.click((await screen.findAllByTitle(t('order.cancel_order')))[0])
    const confirm = within(screen.getByRole('alertdialog'))
    expect(confirm.getByText(t('order.cancel_question', { value: 'AB-{value}' }))).toBeVisible()
    expect(update).not.toHaveBeenCalled()
    fireEvent.click(confirm.getByText(t('common.confirm')))
    expect(update).toHaveBeenCalledWith(7, { status: 'cancelled' })
  })

  const job = { id: 4, item_name: 'Clip', status: 'scheduled', printer_id: 9 } as Job
  const detail = { ...job, file_print_record: {
    total: 8, completed: 5, failed: 2, stopped: 1, last_failed_reason: 'first_layer',
    on_this_printer: { completed: 1, failed: 2, stopped: 0 },
  } }
  const line = locale === 'de'
    ? 'Letzte 8 Drucke dieser Datei: 5 abgeschlossen, 2 fehlgeschlagen, 1 gestoppt. Letzter Fehldruck: Erste Schicht haftete nicht. Auf diesem Drucker: 1 abgeschlossen, 2 fehlgeschlagen.'
    : 'このファイルの直近8回の印刷：完了5回、失敗2回、停止1回。 前回の失敗理由：最初のレイヤーが定着しなかった。 このプリンターでは完了1回、失敗2回。'
  it(`shows the ${locale} file record only after opening dispatch`, async () => {
    const get = vi.spyOn(jobs, 'get').mockResolvedValue(detail)
    const t = mount(locale, <Jobs />, '/jobs')
    expect(get).not.toHaveBeenCalled()
    fireEvent.click(screen.getAllByLabelText(t('jobs.send'))[0])
    expect(await within(screen.getByRole('alertdialog')).findByText(line)).toBeVisible()
    expect(get).toHaveBeenCalledWith(4)
  })

  it(`shows the ${locale} file record in Timeline job details`, async () => {
    vi.spyOn(jobs, 'get').mockResolvedValue(detail)
    mount(locale, <TimelineJobDetail block={{ job_id: 4, printer_id: 9, printer_name: 'P-9' }} />)
    expect(await screen.findByText(line)).toBeVisible()
  })

  it(`updates the ${locale} file record when changing printers in manual start`, async () => {
    vi.spyOn(jobs, 'manualPreview').mockResolvedValueOnce(detail).mockResolvedValue({ ...job, manual_print_name: 'Next.gcode' })
    const t = mount(locale, <ManualRun job={job} />)
    vi.mocked(printers.list).mockResolvedValue([9, 10].map(id => ({ id, name: 'P-' + id, is_active: true })) as Awaited<ReturnType<typeof printers.list>>)
    fireEvent.click(screen.getByText(t('jobRun.start_by_hand')))
    expect(await screen.findByText(line)).toBeVisible()
    fireEvent.change(screen.getByRole('combobox'), { target: { value: '10' } })
    await screen.findByText(/Next.gcode/)
    expect(screen.queryByText(line)).toBeNull()
    expect(screen.queryByText(/Letzte .* Drucke|このファイルの直近/)).toBeNull()
  })

  it(`omits the ${locale} record from job details when history is unavailable`, async () => {
    vi.spyOn(jobs, 'get').mockResolvedValue(job)
    mount(locale, <TimelineJobDetail block={{ job_id: 4, printer_id: 9, printer_name: 'P-9' }} />)
    await screen.findByText('Clip')
    expect(screen.queryByText(/Letzte .* Drucke|このファイルの直近/)).toBeNull()
  })

  it(`warns in ${locale} that dispatch starts printing automatically`, async () => {
    const get = vi.spyOn(jobs, 'get').mockResolvedValue(job)
    const dispatch = vi.spyOn(jobs, 'dispatch').mockRejectedValue(new Error('Unexpected dispatch'))
    const t = mount(locale, <Jobs />, '/jobs')
    fireEvent.click(screen.getAllByLabelText(t('jobs.send'))[0])
    const dialog = screen.getByRole('alertdialog')
    expect(get).toHaveBeenCalledWith(4)
    await get.mock.results[0].value
    expect(dialog).not.toHaveTextContent(/Letzte .* Drucke|このファイルの直近/)
    expect(dialog).toHaveTextContent(t('jobs.automatic', { name: 'Bracket', printer: 'P-9' }))
    expect(dialog).toHaveTextContent(t('jobs.clear_bed'))
    fireEvent.click(within(dialog).getByText(t('common.cancel')))
    expect(dispatch).not.toHaveBeenCalled()
  })

  it(`explains manual start in ${locale} and keeps unknown statuses verbatim`, () => {
    const t = mount(locale, <ManualRun job={{ id: 1, status: 'pending', item_name: 'Bracket' } as Job} />)
    const label = t('jobRun.start_by_hand')
    fireEvent.click(screen.getByText(label))
    const dialog = within(screen.getByRole('dialog', { name: label + ' · Bracket' }))
    expect(dialog.getByText(t('jobRun.manual'))).toBeVisible()
    expect(dialog.getByRole('button', { name: label })).toBeDisabled()
    expect(jobStatusLabel('failed', t)).toBe(t('jobs.failed'))
    for (const status of ['NEW_phase-2', '__proto__']) {
      expect(orderStatusLabel(status, t)).toBe(status)
      expect(jobStatusLabel(status, t)).toBe(status)
    }
  })
}
