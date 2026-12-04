import { afterEach, expect, it, vi } from 'vitest'
import { act, cleanup, fireEvent, render, screen } from '@testing-library/react'
import CodeScanner from './CodeScanner'
import QRScannerModal from '../inventory/QRScannerModal'

vi.mock('../../api', () => ({ printers: { list: async () => [] } }))
afterEach(() => { cleanup(); vi.unstubAllGlobals() })

it('keeps typed input until submission succeeds and retries the camera on reopening', async () => {
  const camera = vi.fn().mockRejectedValue(new Error('denied'))
  vi.stubGlobal('navigator', Object.assign(Object.create(navigator), { mediaDevices: { getUserMedia: camera } }))
  let resolve!: () => void
  const onCode = vi.fn(() => new Promise<void>(done => { resolve = done }))
  const view = render(<CodeScanner label="Code" onCode={onCode} />)
  const input = await screen.findByLabelText('Code')
  fireEvent.change(input, { target: { value: 'serial' } })
  expect(fireEvent.keyDown(input, { key: 'Enter' })).toBe(true)
  fireEvent.click(screen.getByRole('button', { name: 'Use code' }))
  expect(input).toHaveValue('serial')
  await act(async () => resolve())
  expect(input).toHaveValue('')
  view.rerender(<CodeScanner label="Code" onCode={onCode} active={false} />)
  view.rerender(<CodeScanner label="Code" onCode={onCode} />)
  await screen.findByLabelText('Code')
  expect(camera).toHaveBeenCalledTimes(2)
})

it('shows spool camera denial in the modal error banner above manual entry', async () => {
  render(<QRScannerModal isOpen onClose={() => {}} />)
  const error = await screen.findByText('Could not access camera. Use manual entry instead.')
  expect(error).toHaveClass('bg-red-900/50', 'text-red-300')
  const input = screen.getByLabelText('Enter spool code manually:')
  expect(error.compareDocumentPosition(input) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy()
})
