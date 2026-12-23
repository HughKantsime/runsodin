import { cleanup, fireEvent, render, screen, waitFor } from '@testing-library/react'
import { afterEach, expect, it, vi } from 'vitest'
import PrinterModal from './PrinterModal'
const api = vi.hoisted(() => ({ testConnection: vi.fn().mockResolvedValue({ success: true }) }))
vi.mock('../../api', () => ({ printers: api, getPlugConfig: vi.fn().mockResolvedValue(null) }))
vi.mock('../../permissions', () => ({ canDo: () => true }))
afterEach(() => { cleanup(); vi.clearAllMocks() })
const printer = { id: 199, name: 'test', model: 'Prusa', slot_count: 1, api_type: 'prusalink', api_host: '192.168.1.44', has_api_key: true }
it.each(['synthetic-key', 'maker|synthetic-pass'])('includes entered credential in test and save: %s', async credential => {
 const submit = vi.fn()
 render(<PrinterModal isOpen onClose={vi.fn()} onSubmit={submit} printer={printer} />)
 fireEvent.change(screen.getByPlaceholderText('PrusaLink API key or username|password'), { target: { value: credential } })
 fireEvent.click(screen.getByRole('button', { name: 'Test Connection' }))
 await waitFor(() => expect(api.testConnection).toHaveBeenCalledWith(expect.objectContaining({ api_key: credential })))
 fireEvent.click(screen.getByRole('button', { name: 'Save Changes' }))
 expect(submit.mock.calls[0][0].api_key).toBe(credential)
})
it('preserves a saved key when editing without replacement', () => {
 const submit = vi.fn()
 render(<PrinterModal isOpen onClose={vi.fn()} onSubmit={submit} printer={printer} />)
 fireEvent.click(screen.getByRole('button', { name: 'Save Changes' }))
 expect(submit.mock.calls[0][0]).not.toHaveProperty('api_key')
})
it('sends the credential when creating a PrusaLink printer', () => {
 const submit = vi.fn()
 const view = render(<PrinterModal isOpen onClose={vi.fn()} onSubmit={submit} />)
 fireEvent.change(screen.getByRole('option', { name: /PrusaLink/ }).closest('select')!, { target: { value: 'prusalink' } })
 fireEvent.change(screen.getByPlaceholderText('e.g., p1s-01, x1c-floor2'), { target: { value: 'prusa-test' } })
 fireEvent.change(screen.getByPlaceholderText('PrusaLink API key or username|password'), { target: { value: 'synthetic-key' } })
 fireEvent.submit(view.container.querySelector('form')!)
 expect(submit).not.toHaveBeenCalled() // never tested: the form asks first
 fireEvent.click(screen.getByRole('button', { name: 'Save anyway' }))
 expect(submit.mock.calls[0][0]).toMatchObject({ api_type: 'prusalink', api_key: 'synthetic-key' })
})

it('requires the Raise3D address and masked access password and displays the reported identity', async () => {
 const submit = vi.fn()
 render(<PrinterModal isOpen onClose={vi.fn()} onSubmit={submit} />)
 const menu = screen.getByRole('option', { name: 'Raise3D (Remote Access API) — Experimental' }).closest('select')!
 fireEvent.change(menu, { target: { value: 'raise3d' } })
 expect(screen.getByRole('note')).toHaveTextContent(/Monitoring only/)
 expect(screen.getByText(/Settings > More Settings > Developer/)).toHaveTextContent(/Remote Access API.*10800/)
 const field = screen.getByLabelText('Access password')
 const host = screen.getByPlaceholderText('e.g., 192.168.1.100')
 expect(field).toHaveAttribute('type', 'password')
 expect(field).toBeRequired()
 expect(host).toBeRequired()
 fireEvent.change(screen.getByPlaceholderText('e.g., p1s-01, x1c-floor2'), { target: { value: 'fixture' } })
 fireEvent.change(host, { target: { value: '192.0.2.60' } })
 const testButton = screen.getByRole('button', { name: 'Test Connection' })
 fireEvent.click(testButton)
 expect(api.testConnection).not.toHaveBeenCalled()
 fireEvent.change(field, { target: { value: 'fixture-only' } })
 api.testConnection.mockResolvedValueOnce({ success: true, model: 'Pro3', detail: 'Pro3, Sample, 1.2' })
 fireEvent.click(testButton)
 expect(await screen.findByText('Connected! Pro3, Sample, 1.2')).toBeInTheDocument()
 expect(api.testConnection).toHaveBeenCalledWith(expect.objectContaining({ api_key: 'fixture-only' }))
 fireEvent.click(screen.getByRole('button', { name: 'Add Printer' }))
 expect(submit.mock.calls[0][0]).toMatchObject({ model: 'Pro3', api_type: 'raise3d', api_key: 'fixture-only' })
 fireEvent.change(menu, { target: { value: 'octoprint' } })
 expect(screen.getByPlaceholderText('OctoPrint application key')).toHaveValue('')
})

it('leaves the saved Raise3D password untouched when editing other details', () => {
 const submit = vi.fn()
 render(<PrinterModal isOpen onClose={vi.fn()} onSubmit={submit} printer={{ ...printer, api_type: 'raise3d' }} />)
 expect(screen.getByLabelText('Access password')).not.toBeRequired()
 fireEvent.click(screen.getByRole('button', { name: 'Save Changes' }))
 expect(submit.mock.calls[0][0]).not.toHaveProperty('api_key')
})

it('ignores a late Raise3D result after the address changes', async () => {
 let answer!: (result: object) => void
 api.testConnection.mockReturnValueOnce(new Promise(resolve => { answer = resolve }))
 render(<PrinterModal isOpen onClose={vi.fn()} onSubmit={vi.fn()} printer={{ ...printer, model: '', api_type: 'raise3d' }} />)
 fireEvent.change(screen.getByLabelText('Access password'), { target: { value: 'fixture-only' } })
 fireEvent.click(screen.getByRole('button', { name: 'Test Connection' }))
 fireEvent.change(screen.getByPlaceholderText('e.g., 192.168.1.100'), { target: { value: '192.0.2.61' } })
 answer({ success: true, model: 'Old printer', detail: 'Old printer' })
 await screen.findByRole('button', { name: 'Test Connection' })
 expect(screen.queryByDisplayValue('Old printer')).not.toBeInTheDocument()
 expect(screen.queryByText(/Connected! Old printer/)).not.toBeInTheDocument()
})
