import { cleanup, fireEvent, render, screen } from '@testing-library/react'
import { afterEach, expect, it, vi } from 'vitest'
import MobileHeader from './MobileHeader'
import { applyTheme } from '../../hooks/themePreferences'
vi.mock('../../BrandingContext', () => ({ useBranding: () => ({ app_name: 'ODIN', logo_url: '/logo.png' }) }))
vi.mock('../shared/GlobalSearch', () => ({ default: () => <input aria-label="Search" /> }))
vi.mock('./ThemeToggle', () => ({ default: () => <button>Theme</button> }))
vi.mock('../notifications/AlertBell', () => ({ default: () => <button>Alerts</button> }))
afterEach(() => { cleanup(); vi.unstubAllGlobals(); applyTheme('dark', 'classic') })
it('Classic keeps the pre-Foundry header spacing and search container at phone width', () => {
  applyTheme('dark', 'classic')
  const { container } = render(<MobileHeader onMenuClick={() => {}} />)
  expect(container.querySelector('header')!.className).toBe('mobile-header md:hidden flex items-center justify-between p-4 shrink-0')
  expect(screen.getByRole('heading').className).toBe('text-sm font-display font-bold')
  expect(screen.getByRole('heading').parentElement!.className).toBe('flex items-center gap-3')
  expect(screen.getByRole('img').className).toBe('h-6 object-contain')
  expect(screen.getByRole('textbox').parentElement!.className).toBe('flex items-center gap-2')
})
it('Foundry keeps the inline search layout above phone width', () => {
  applyTheme('dark', 'foundry')
  render(<MobileHeader onMenuClick={() => {}} />)
  expect(screen.getByRole('textbox').parentElement!.className).toBe('mobile-header-actions flex flex-1 min-w-0 items-center justify-end gap-2')
  expect(screen.getByRole('heading').parentElement!.className).toBe('flex items-center gap-3 min-w-0 shrink-0 max-w-[28%]')
  expect(screen.getByRole('heading')).toHaveClass('truncate')
})
it('Foundry gives the name the remaining phone width until search expands', () => {
  vi.stubGlobal('matchMedia', (query: string) => ({ matches: query === '(max-width: 639px)' }))
  applyTheme('dark', 'foundry')
  render(<MobileHeader onMenuClick={() => {}} />)
  const heading = screen.getByRole('heading')
  const brand = heading.parentElement!
  const search = screen.getByRole('button', { name: 'Search' })
  const actions = search.parentElement!
  expect(brand.className).toBe('flex items-center gap-3 min-w-0 flex-1')
  expect(heading).toHaveClass('truncate')
  expect(screen.getByRole('img')).toHaveClass('h-6', 'max-w-8', 'shrink-0')
  expect(actions.className).toBe('flex flex-none items-center gap-2')
  fireEvent.click(search)
  expect(screen.getByRole('textbox')).toHaveFocus()
  expect(brand.className).toBe('flex items-center gap-3 min-w-0 shrink-0 max-w-[28%] hidden')
  expect(actions.className).toBe('mobile-header-actions flex flex-1 min-w-0 items-center justify-end gap-2 w-full')
})
