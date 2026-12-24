import '../../test/preloadLocales'
import { I18nProvider } from '../../contexts/I18nContext'
import { translator } from '../../i18n/translate'
import { cleanup, fireEvent, render, screen, waitFor } from '@testing-library/react'
import { afterEach, beforeEach, expect, it, vi } from 'vitest'
import TraceabilityPanel from './TraceabilityPanel'
import { traceability } from '../../api/traceability'
const access = vi.hoisted(() => ({ licensed: true, allowed: true, admin: true }))
vi.mock('../../LicenseContext', () => ({ useLicense: () => ({ hasFeature: () => access.licensed }) }))
vi.mock('../../permissions', () => ({ canDo: (action: string) => access.allowed && (access.admin || action !== 'jobs.traceability_fields'), getCurrentUser: () => ({ role: "admin", group_id: 1 }) }))
vi.mock('../../api/traceability', () => ({ traceability: { fields: vi.fn(), saveFields: vi.fn(), saveValues: vi.fn(), get: vi.fn(), inspect: vi.fn(), deliver: vi.fn(), certificate: vi.fn(), batch: vi.fn(), policies: vi.fn(), policy: vi.fn() } }))
const record = { job_id: 12, attempt: 0, captured_at: '2026-11-05', inspection_required: true, inspection: { inspection_result: null, inspection_notes: null, inspected_by: null, inspected_at: null }, delivery: { delivered_at: null, delivered_by: null }, file: { name: 'part.gcode', sha256: 'a'.repeat(64) } }
beforeEach(() => { access.licensed = true; access.allowed = true; access.admin = true; vi.mocked(traceability.get).mockResolvedValue(record) })
afterEach(() => { cleanup(); vi.clearAllMocks(); localStorage.removeItem('odin-locale') })
it.each(['pass', 'fail', 'review_pending'])('only translates known inspection results: %s', async result => {
  localStorage.setItem('odin-locale', 'ja')
  const t = translator('ja')
  vi.mocked(traceability.get).mockResolvedValueOnce({ ...record, inspection: { ...record.inspection, inspection_result: result as 'pass' | 'fail' } })
  render(<I18nProvider><TraceabilityPanel /></I18nProvider>)
  fireEvent.change(screen.getByLabelText(t('piece.traceability_job_id')), { target: { value: '12' } })
  fireEvent.click(screen.getByText(t('piece.load_record')))
  const value = result === 'review_pending' ? result : t('piece.' + result)
  expect(await screen.findByText(t('piece.inspection', { value, other: t('piece.mandatory') }))).toBeInTheDocument()
})
it('hides the feature without entitlement or RBAC permission', () => {
  access.licensed = false
  const { rerender } = render(<TraceabilityPanel />)
  expect(screen.queryByText('Part traceability & certificates')).not.toBeInTheDocument()
  access.licensed = true; access.allowed = false; rerender(<TraceabilityPanel />)
  expect(screen.queryByText('Part traceability & certificates')).not.toBeInTheDocument()
})
it('loads evidence, blocks uninspected delivery, saves inspection and downloads the bundle', async () => {
  render(<TraceabilityPanel />)
  fireEvent.change(screen.getByLabelText('Traceability job ID'), { target: { value: '12' } })
  fireEvent.click(screen.getByText('Load record'))
  await screen.findByText('File: part.gcode')
  expect(screen.getByText('Mark delivered')).toBeDisabled()
  const inspected = { ...record, inspection: { ...record.inspection, inspection_result: 'pass' as const, inspection_notes: 'Measured' } }
  vi.mocked(traceability.inspect).mockResolvedValue(inspected)
  fireEvent.change(screen.getByLabelText('Inspection notes'), { target: { value: 'Measured' } })
  fireEvent.click(screen.getByText('Save inspection'))
  await waitFor(() => expect(traceability.inspect).toHaveBeenCalledWith(12, 'pass', 'Measured'))
  await waitFor(() => expect(screen.getByText('Mark delivered')).not.toBeDisabled())
  fireEvent.click(screen.getByText('Download signed certificate'))
  await waitFor(() => expect(traceability.certificate).toHaveBeenCalledWith(12))
})
it('surfaces server refusals and clears old records on a different job selection', async () => {
  render(<TraceabilityPanel />)
  fireEvent.change(screen.getByLabelText('Traceability job ID'), { target: { value: '12' } })
  fireEvent.click(screen.getByText('Load record'))
  await screen.findByText('File: part.gcode')
  fireEvent.change(screen.getByLabelText('Traceability job ID'), { target: { value: '13' } })
  expect(screen.queryByText('File: part.gcode')).not.toBeInTheDocument()
  vi.mocked(traceability.get).mockRejectedValueOnce(new Error('Job not found'))
  fireEvent.click(screen.getByText('Load record'))
  expect(await screen.findByRole('alert')).toHaveTextContent('Job not found')
})
it('submits a tenant policy and reloads the policy list', async () => {
  vi.mocked(traceability.policies).mockResolvedValue([{ org_id: 1, target_kind: 'printer_tag', target_key: 'QA', required: true }])
  render(<TraceabilityPanel />)
  fireEvent.change(screen.getByLabelText('Organization ID (0 for platform)'), { target: { value: '1' } })
  fireEvent.change(screen.getByLabelText('Tag or product ID'), { target: { value: 'QA' } })
  fireEvent.click(screen.getByText('Save policy'))
  await waitFor(() => expect(traceability.policy).toHaveBeenCalledWith({ org_id: 1, target_kind: 'printer_tag', target_key: 'QA', required: true }))
  expect(await screen.findByText('Printer tag QA: required')).toBeInTheDocument()
})

const lot = { key: 'a', label: 'Lot', kind: 'text' as const, required: true, retired: false }
const finish = { key: 'b', label: 'Finish', kind: 'choice' as const, choices: ['Gloss', 'Matte'], required: false, retired: false }
const custom = { ...record, inspection_required: false, custom_field_definitions: [lot, finish], custom_fields_missing: ['Lot'] }
const filled = { ...custom, custom_fields_missing: [], custom_fields: [
  { key: 'a', label: 'Lot', type: 'text' as const, value: 'L1', entered_by: 1, entered_at: 'now' },
] }

async function openRecord() {
  render(<TraceabilityPanel />)
  fireEvent.click(screen.getByText('Part traceability & certificates'))
  fireEvent.change(screen.getByLabelText('Traceability job ID'), { target: { value: '12' } })
  fireEvent.click(screen.getByText('Load record'))
  await screen.findByText('File: part.gcode')
}

async function loadSettings() {
  fireEvent.click(screen.getByText('Custom fields and certificate layout'))
  fireEvent.click(screen.getByText('Load field settings'))
  await screen.findByText('Certificate sections')
}

it.each(['retired', 'removed'])('drops unsaved values when a field is %s', async action => {
  const remaining = { ...filled, custom_field_definitions: [lot] }
  vi.mocked(traceability.get).mockResolvedValueOnce(filled).mockResolvedValueOnce(remaining)
  vi.mocked(traceability.fields).mockResolvedValueOnce({ org_id: 1, fields: [lot, finish] })
  vi.mocked(traceability.saveFields).mockImplementationOnce(async s => s)
  vi.mocked(traceability.saveValues).mockResolvedValueOnce(remaining)
  await openRecord()
  fireEvent.change(screen.getByLabelText('Finish'), { target: { value: 'Gloss' } })
  expect(screen.getByText('Mark delivered')).toBeDisabled()
  await loadSettings()
  fireEvent.click(action === 'retired' ? screen.getAllByLabelText('Retired')[1] : screen.getAllByText('Remove')[1])
  fireEvent.click(screen.getByText('Save fields and layout'))
  await waitFor(() => expect(screen.getByText('Mark delivered')).toBeEnabled())
  expect(screen.getByText('Save field values')).toBeDisabled()
  fireEvent.change(screen.getByLabelText('Lot (required)'), { target: { value: 'L2' } })
  fireEvent.click(screen.getByText('Save field values'))
  await waitFor(() => expect(traceability.saveValues).toHaveBeenCalledWith(12, 0, { a: 'L2' }))
})

it('keeps blank choice lines while editing and drops them on save', async () => {
  vi.mocked(traceability.fields).mockResolvedValueOnce({ org_id: 1, fields: [finish] })
  vi.mocked(traceability.saveFields).mockImplementationOnce(async s => s)
  await openRecord()
  await loadSettings()
  const choices = screen.getByLabelText('Choices (one per line)')
  fireEvent.change(choices, { target: { value: 'Red\n' } })
  expect(choices).toHaveValue('Red\n')
  fireEvent.change(choices, { target: { value: 'Red\n  \nBlue\n' } })
  fireEvent.click(screen.getByText('Save fields and layout'))
  await screen.findByText('Settings saved')
  expect(traceability.saveFields).toHaveBeenCalledWith({ org_id: 1, fields: [{ ...finish, choices: ['Red', 'Blue'] }] })
})

it('allows another field when one of the 30 in use is retired', async () => {
  const fields = Array.from({ length: 30 }, (_, i) => ({ ...lot, key: String(i) }))
  vi.mocked(traceability.fields).mockResolvedValueOnce({ org_id: 1, fields })
  await openRecord()
  await loadSettings()
  expect(screen.getByText('Add field')).toBeDisabled()
  fireEvent.click(screen.getAllByLabelText('Retired')[0])
  expect(screen.getByText('Add field')).toBeEnabled()
})

it('resets a saved or edited layout on the next save and keeps field edits', async () => {
  const reset = 'Use the standard certificate layout'
  vi.mocked(traceability.fields).mockResolvedValueOnce({ org_id: 1, fields: [lot], layout: ['printer'] })
  const fields = [{ ...lot, label: 'Batch' }]
  vi.mocked(traceability.saveFields).mockResolvedValueOnce({ org_id: 1, fields, layout: null })
  await openRecord()
  await loadSettings()
  fireEvent.change(screen.getByDisplayValue('Lot'), { target: { value: 'Batch' } })
  expect(screen.getByLabelText('File')).not.toBeChecked()
  fireEvent.click(screen.getByText(reset))
  expect(screen.getByLabelText('File')).toBeChecked()
  expect(screen.getByLabelText('Move File up')).toBeDisabled()
  expect(traceability.saveFields).not.toHaveBeenCalled()
  fireEvent.click(screen.getByText('Save fields and layout'))
  await screen.findByText('Settings saved')
  expect(traceability.saveFields).toHaveBeenCalledWith({ org_id: 1, fields, reset_layout: true })
  expect(screen.queryByText(reset)).toBeNull()
  fireEvent.click(screen.getByLabelText('File'))
  expect(screen.getByText(reset)).toBeVisible()
})

it('lets the server check text length and scrolls to and focuses its refusal', async () => {
  const original = Element.prototype.scrollIntoView
  const scroll = vi.fn()
  Element.prototype.scrollIntoView = scroll
  try {
    vi.mocked(traceability.get).mockResolvedValueOnce(custom)
    const message = 'Lot: at most 500 characters'
    vi.mocked(traceability.saveValues).mockRejectedValueOnce(new Error(message))
    await openRecord()
    const input = screen.getByLabelText('Lot (required)')
    expect(input).not.toHaveAttribute('maxlength')
    fireEvent.change(input, { target: { value: 'a'.repeat(501) } })
    fireEvent.click(screen.getByText('Save field values'))
    const alert = await screen.findByRole('alert')
    expect(alert).toHaveTextContent(message)
    expect(alert).toHaveFocus()
    expect(scroll.mock.contexts).toContain(alert)
  } finally { Element.prototype.scrollIntoView = original }
})

it('allows inspectors to fill required values without loading admin settings', async () => {
  access.admin = false
  vi.mocked(traceability.get).mockResolvedValueOnce(custom)
  vi.mocked(traceability.saveValues).mockResolvedValueOnce(filled)
  await openRecord()
  expect(traceability.fields).not.toHaveBeenCalled()
  expect(screen.queryByText('Custom fields and certificate layout')).toBeNull()
  expect(screen.getByText('Mark delivered')).toBeDisabled()
  expect(screen.getByText('Fill in Lot before delivery.')).toBeInTheDocument()
  fireEvent.change(screen.getByLabelText('Lot (required)'), { target: { value: 'L1' } })
  fireEvent.click(screen.getByText('Save field values'))
  await waitFor(() => expect(screen.getByText('Mark delivered')).toBeEnabled())
  expect(traceability.saveValues).toHaveBeenCalledWith(12, 0, { a: 'L1' })
  vi.mocked(traceability.saveValues).mockRejectedValueOnce(new Error('This field is no longer in use'))
  fireEvent.change(screen.getByLabelText('Lot (required)'), { target: { value: '' } })
  fireEvent.click(screen.getByText('Save field values'))
  expect(await screen.findByRole('alert')).toHaveTextContent('This field is no longer in use')
  expect(traceability.saveValues).toHaveBeenLastCalledWith(12, 0, { a: null })
  expect(screen.getByText('Mark delivered')).toBeDisabled()
  fireEvent.change(screen.getByLabelText('Lot (required)'), { target: { value: 'L1' } })
  expect(screen.getByText('Mark delivered')).toBeEnabled()
})

it('displays delivered values without editable controls', async () => {
  vi.mocked(traceability.get).mockResolvedValueOnce({ ...filled, delivery: { delivered_at: 'now', delivered_by: 1 } })
  await openRecord()
  expect(screen.getByText('Locked: delivered')).toBeVisible()
  expect(screen.getByText('L1')).toBeInTheDocument()
  expect(screen.queryByText('Save field values')).toBeNull()
  expect(screen.getByText('Mark delivered')).toBeDisabled()
})

it('shows how to add fields on an empty record', async () => {
  await openRecord()
  expect(screen.getByText('No custom fields. An administrator can add them below.')).toBeVisible()
})

it('loads on request, edits, reorders and retires fields and selects certificate sections', async () => {
  const settings = { org_id: 1, fields: [lot, finish], layout: ['file', 'printer', 'nozzle'] }
  vi.mocked(traceability.fields).mockResolvedValueOnce(settings)
  vi.mocked(traceability.saveFields).mockImplementationOnce(async s => s)
  render(<TraceabilityPanel />)
  expect(traceability.fields).not.toHaveBeenCalled()
  fireEvent.click(screen.getByText('Part traceability & certificates'))
  await loadSettings()
  expect(traceability.fields).toHaveBeenCalledWith(1)
  fireEvent.click(screen.getByLabelText('Move Finish up'))
  fireEvent.change(screen.getByDisplayValue('Lot'), { target: { value: 'Batch' } })
  fireEvent.click(screen.getAllByLabelText('Retired')[1])
  fireEvent.click(screen.getByText('Add field'))
  fireEvent.change(screen.getAllByLabelText('Label')[2], { target: { value: 'Weight' } })
  fireEvent.change(screen.getAllByLabelText('Type')[2], { target: { value: 'number' } })
  fireEvent.click(screen.getAllByLabelText('required')[2])
  fireEvent.click(screen.getByLabelText('Move Printer up'))
  fireEvent.click(screen.getByLabelText('Nozzle'))
  fireEvent.click(screen.getByText('Save fields and layout'))
  await screen.findByText('Settings saved')
  expect(traceability.saveFields).toHaveBeenCalledWith({ org_id: 1, fields: [
    finish, { ...lot, retired: true, label: 'Batch' },
    { label: 'Weight', kind: 'number', choices: null, required: true, retired: false },
  ], layout: ['printer', 'file'] })
})
