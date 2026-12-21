import { act, cleanup, fireEvent, render, screen, within } from '@testing-library/react'
import { MemoryRouter, useLocation } from 'react-router-dom'
import { afterEach, expect, it, vi } from 'vitest'
import { search } from '../../api'
import { applyTheme } from '../../hooks/themePreferences'
import MobileHeader from '../layout/MobileHeader'
import GlobalSearch from './GlobalSearch'

vi.mock('../../api', () => ({ search: { query: vi.fn() } }))
vi.mock('../../LicenseContext', () => ({ useLicense: () => ({ isPro: true }) }))
vi.mock('../../permissions', () => ({ canAccessPage: () => true }))
vi.mock('../../BrandingContext', () => ({ useBranding: () => ({ app_name: 'ODIN' }) }))
vi.mock('../layout/ThemeToggle', () => ({ default: () => null }))
vi.mock('../notifications/AlertBell', () => ({ default: () => null }))

const results = {
  orders: [{ id: 1, name: 'Gear order' }],
  products: [{ id: 1, name: 'Gear product' }],
  models: [{ id: 1, name: 'Gear A' }, { id: 2, name: 'Gear B' }],
  jobs: [{ id: 1, name: 'Gear job' }],
  spools: [],
  printers: [{ id: 1, name: 'Gear printer' }],
}

function Location() {
  const { pathname, search } = useLocation()
  return <output data-testid="route">{pathname}{search}</output>
}

async function showResults(phone = false) {
  vi.mocked(search.query).mockResolvedValue(results)
  vi.stubGlobal('matchMedia', (query: string) => ({ matches: phone && query === '(max-width: 639px)' }))
  render(<MemoryRouter><Location />{phone ? <MobileHeader onMenuClick={vi.fn()} /> : <GlobalSearch />}</MemoryRouter>)
  if (phone) fireEvent.click(screen.getByRole('button', { name: 'Search' }))
  const input = screen.getByRole('combobox')
  act(() => input.focus())
  fireEvent.change(input, { target: { value: 'gear' } })
  await screen.findByText('Printers')
  return input
}

afterEach(() => {
  cleanup()
  vi.unstubAllGlobals()
  applyTheme('dark', 'classic')
})

it.each(['classic', 'foundry'] as const)('%s keeps focus and stops at both ends across groups', async family => {
  applyTheme('dark', family)
  const input = await showResults()
  const list = screen.getByRole('listbox')
  expect(input).toHaveAttribute('aria-controls', list.id)
  expect(input).toHaveAttribute('aria-expanded', 'true')
  expect(input).not.toHaveAttribute('aria-activedescendant')
  expect(fireEvent.keyDown(input, { key: 'Enter' })).toBe(true)
  expect(screen.getByTestId('route').textContent).toBe('/')
  const options = within(list).getAllByRole('option', { selected: false })
  expect(options).toHaveLength(6)
  expect(new Set(options.map(o => o.id)).size).toBe(6)
  function move(key: string, index: number) {
    expect(fireEvent.keyDown(input, { key })).toBe(false)
    expect(input).toHaveFocus()
    expect(input).toHaveAttribute('aria-activedescendant', options[index].id)
    expect(within(list).getByRole('option', { selected: true })).toBe(options[index])
  }
  move('ArrowDown', 0)
  move('ArrowUp', 0)
  for (let i = 1; i < options.length; i++) move('ArrowDown', i)
  move('ArrowDown', 5)
  move('ArrowUp', 4)
  move('ArrowUp', 3)
  for (const key of ['Home', 'End']) expect(fireEvent.keyDown(input, { key })).toBe(true)
  fireEvent.keyDown(input, { key: 'Enter' })
  expect(screen.getByTestId('route').textContent).toBe('/models?highlight=2')
  expect(input).toHaveValue('')
  expect(input).not.toHaveAttribute('aria-activedescendant')
  expect(screen.queryByRole('listbox')).toBeNull()
})

it('scrolls to the active result and uses a single highlight for mouse and keyboard', async () => {
  const input = await showResults()
  const options = screen.getAllByRole('option')
  const printer = options[5]
  printer.scrollIntoView = vi.fn()
  fireEvent.keyDown(input, { key: 'ArrowUp' })
  expect(printer.scrollIntoView).toHaveBeenCalledWith(expect.objectContaining({ block: 'nearest' }))
  fireEvent.mouseMove(options[2])
  expect(screen.getByRole('option', { selected: true })).toBe(options[2])
  fireEvent.keyDown(input, { key: 'ArrowUp' })
  expect(screen.getByRole('option', { selected: true })).toBe(options[1])
  fireEvent.keyDown(input, { key: 'Enter' })
  expect(screen.getByTestId('route').textContent).toBe('/products?highlight=1')
})

it('drops the active result on edit and leaves Enter alone for fresh results', async () => {
  const input = await showResults()
  fireEvent.keyDown(input, { key: 'ArrowDown' })
  expect(input).toHaveAttribute('aria-activedescendant')
  fireEvent.change(input, { target: { value: 'gears' } })
  expect(input).not.toHaveAttribute('aria-activedescendant')
  expect(fireEvent.keyDown(input, { key: 'ArrowDown' })).toBe(true)
  await screen.findByText('Printers')
  expect(fireEvent.keyDown(input, { key: 'Enter' })).toBe(true)
  expect(screen.getByTestId('route').textContent).toBe('/')
})

it.each([false, true])('Escape keeps the field focused and typing opens results again (phone %s)', async phone => {
  const input = await showResults(phone)
  fireEvent.keyDown(input, { key: 'ArrowDown' })
  fireEvent.keyDown(input, { key: 'Escape' })
  expect(screen.queryByRole('listbox')).toBeNull()
  expect(input).toHaveFocus()
  expect(input).toHaveValue('')
  expect(input).toHaveAttribute('aria-expanded', 'false')
  expect(input).not.toHaveAttribute('aria-activedescendant')
  fireEvent.change(input, { target: { value: 'ge' } })
  expect(screen.getByRole('listbox')).toBeInTheDocument()
  if (phone) {
    fireEvent.keyDown(input, { key: 'Escape' })
    fireEvent.keyDown(input, { key: 'Escape' })
    expect(screen.getByRole('button', { name: 'Search' })).toHaveFocus()
  }
})
