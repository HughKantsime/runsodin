import { cleanup, render, screen } from '@testing-library/react'
import { afterEach, expect, it, vi } from 'vitest'
import { getCurrentUser } from '../../permissions'
import RecoveryNote from './RecoveryNote'

vi.mock('../../permissions', () => ({ getCurrentUser: vi.fn() }))
afterEach(() => { cleanup(); vi.resetAllMocks() })

it('links an administrator to the unresolved start without announcing every poll', () => {
  vi.mocked(getCurrentUser).mockReturnValue({ username: 'admin', role: 'admin' })
  const { container } = render(<RecoveryNote printer={{ id: 7, dispatch_needs_recovery: true }} />)
  expect(container.textContent).toBe('This printer has an unresolved start. An administrator can release it from the printer’s Dispatch recovery panel.')
  expect(screen.getByRole('link', { name: 'Dispatch recovery panel' })).toHaveAttribute('href', '/printers/7#dispatch-recovery')
  expect(screen.queryByRole('status')).toBeNull()
})

it.each([
  { role: 'operator', printer: { id: 7, dispatch_needs_recovery: true } },
  { role: 'admin', printer: { id: 7, dispatch_needs_recovery: false } },
  { role: 'admin', printer: { id: 7 } },
])('hides recovery for $role with $printer', ({ role, printer }) => {
  vi.mocked(getCurrentUser).mockReturnValue({ username: role, role })
  expect(render(<RecoveryNote printer={printer} />).container).toBeEmptyDOMElement()
})
