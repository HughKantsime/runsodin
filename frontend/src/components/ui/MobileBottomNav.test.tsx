import { cleanup, fireEvent, render, screen, within } from '@testing-library/react'
import { MemoryRouter } from 'react-router-dom'
import { afterEach, expect, it, vi } from 'vitest'
import MobileBottomNav, { MobileBottomBar } from './MobileBottomNav'

const denied = new Set<string>()
vi.mock('../../permissions', () => ({
  canAccessPage: (page: string) => !denied.has(page),
  canDo: () => true,
}))
vi.mock('../../hooks/useNavigationAccess', () => ({
  default: () => ({
    lic: { hasFeature: () => true },
    showOrders: true, showMaintenance: true, showAnalytics: true,
  }),
}))

afterEach(() => {
  cleanup()
  denied.clear()
})

function links(role: 'navigation' | 'dialog') {
  return within(screen.getByRole(role)).queryAllByRole('link').map(link => link.getAttribute('href'))
}

function openMore() {
  fireEvent.click(screen.getByRole('button', { name: 'More' }))
  return links('dialog')
}

it('hides restricted More pages, including Plate plans when Models is denied', () => {
  for (const page of ['upload', 'timeline', 'models', 'spools']) denied.add(page)
  render(<MobileBottomNav />, { wrapper: MemoryRouter })
  expect(openMore()).toEqual([
    '/orders', '/alerts', '/detections', '/archives', '/analytics', '/maintenance', '/settings',
  ])
})

it('keeps the other tabs and More when Cameras is denied', () => {
  denied.add('cameras')
  render(<MobileBottomNav />, { wrapper: MemoryRouter })
  expect(links('navigation')).toEqual(['/', '/printers', '/jobs'])
  expect(screen.getByRole('button', { name: 'More' })).toBeInTheDocument()
})

it('restores the original tab and More order when the role gains full access', () => {
  for (const page of ['dashboard', 'printers', 'jobs', 'cameras']) denied.add(page)
  const view = render(<MobileBottomNav />, { wrapper: MemoryRouter })
  expect(links('navigation')).toEqual([])
  expect(screen.getByRole('button', { name: 'More' })).toBeInTheDocument()

  denied.clear()
  view.rerender(<MobileBottomNav />)
  expect(links('navigation')).toEqual(['/', '/printers', '/jobs', '/cameras'])
  expect(openMore()).toEqual([
    '/upload', '/timeline', '/orders', '/models', '/plate-plans', '/spools',
    '/alerts', '/detections', '/archives', '/analytics', '/maintenance', '/settings',
  ])
})

it('omits the More button when the filtered list is empty', () => {
  // Alerts, Detections and Archives are available to every role today.
  render(<MobileBottomBar primaryItems={[]} moreItems={[]} />, { wrapper: MemoryRouter })
  expect(screen.queryByRole('button', { name: 'More' })).not.toBeInTheDocument()
})
