// B217 e: the drop zone names every file type the upload accepts, from the one list the page uses.
import { cleanup, fireEvent, render, screen } from '@testing-library/react'
import { MemoryRouter } from 'react-router-dom'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { afterEach, expect, test, vi } from 'vitest'
import Upload from './Upload'

const notices = vi.hoisted(() => ({ plain: vi.fn(), success: vi.fn(), error: vi.fn() }))
vi.mock('react-hot-toast', () => ({ default: Object.assign(notices.plain, notices) }))
vi.mock('../../api', () => ({
  filaments: { combined: vi.fn().mockResolvedValue([]) }, printFiles: { list: vi.fn().mockResolvedValue([]) }, getApprovalSetting: vi.fn().mockResolvedValue({ require_job_approval: false }),
  models: { update: vi.fn(), schedule: vi.fn(), getVariants: vi.fn(), scheduleOptions: vi.fn(), listWithPricing: vi.fn().mockResolvedValue([]) },
  printers: { list: vi.fn().mockResolvedValue([]) },
}))
vi.mock('../../permissions', () => ({ getCurrentUser: () => ({ id: 3, role: 'operator' }), canDo: () => true }))
vi.mock('../../contexts/OrgContext', () => ({ useOrg: () => ({ orgId: 1 }) }))
afterEach(() => { cleanup(); vi.clearAllMocks() })

function mount() {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false }, mutations: { retry: false } } })
  return render(<QueryClientProvider client={client}><MemoryRouter initialEntries={['/upload']}><Upload /></MemoryRouter></QueryClientProvider>)
}

test('the drop zone text, the file picker, the page subtitle and the refusal all name the same accepted types', () => {
  const view = mount()
  const accepted = view.container.querySelector('input[type=file]')!.getAttribute('accept')!.split(',')
  expect(accepted).toContain('.bgcode')
  expect(accepted.length).toBeGreaterThanOrEqual(3)

  const hint = screen.getByText(/^Drop a .* file here$/)
  for (const extension of accepted) expect(hint).toHaveTextContent(extension)
  expect(hint).toHaveTextContent(`Drop a ${accepted.slice(0, -1).join(', ')} or ${accepted[accepted.length - 1]} file here`)
  expect(screen.queryByText('Drop .3mf or G-code file here')).not.toBeInTheDocument()
  expect(screen.getByText(`Add files to your model library (${accepted.join(', ')})`)).toBeInTheDocument()

  fireEvent.drop(hint, { dataTransfer: { files: [new File(['x'], 'notes.txt')] } })
  expect(notices.error).toHaveBeenCalledWith(`Supported files: ${accepted.join(', ')}`)
})
