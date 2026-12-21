import { cleanup, fireEvent, render, screen, within } from '@testing-library/react'
import { afterEach, expect, it, vi } from 'vitest'
import { getCurrentUser } from '../../permissions'
import { apiTokens } from '../../api'
import TVDisplayLink from './TVDisplayLink'

vi.mock('../../permissions', () => ({ getCurrentUser: vi.fn() }))
vi.mock('../../api', () => ({ apiTokens: { create: vi.fn() } }))

afterEach(() => { cleanup(); vi.resetAllMocks(); vi.unstubAllGlobals() })

it('hides creation from viewers', () => {
  vi.mocked(getCurrentUser).mockReturnValue({ role: 'viewer' } as any)
  render(<TVDisplayLink />)
  expect(screen.queryByRole('button')).toBeNull()
})

it.each(['admin', 'operator'])('lets an %s copy the link only at creation', async role => {
  const writeText = vi.fn().mockResolvedValue(undefined)
  vi.stubGlobal('navigator', { clipboard: { writeText } })
  vi.mocked(getCurrentUser).mockReturnValue({ role } as any)
  vi.mocked(apiTokens.create).mockResolvedValue({ token: 'test-link' } as any)
  render(<TVDisplayLink />)
  const button = screen.getByRole('button', { name: 'Create TV display link' })
  fireEvent.click(button)
  const dialog = within(screen.getByRole('dialog'))
  fireEvent.change(dialog.getByLabelText('Display name'), { target: { value: 'Office' } })
  expect(dialog.getByRole('spinbutton')).toHaveValue(90)
  expect(dialog.getByRole('switch')).not.toBeChecked()
  if (role === 'admin') fireEvent.click(dialog.getByRole('switch'))
  fireEvent.click(dialog.getByRole('button', { name: 'Create TV display link' }))
  fireEvent.click(await dialog.findByText('Copy'))
  expect(apiTokens.create).toHaveBeenCalledWith({ name: 'Office', expires_days: 90,
    scopes: role === 'admin' ? ['display:tv', 'display:cameras'] : ['display:tv'] })
  expect(writeText).toHaveBeenCalledWith(location.origin + '/tv#display=test-link')
  expect(await dialog.findByText('Link copied')).toBeInTheDocument()
  fireEvent.click(dialog.getByText('Close'))
  fireEvent.click(button)
  expect(screen.queryByDisplayValue(/#display=/)).toBeNull()
})
