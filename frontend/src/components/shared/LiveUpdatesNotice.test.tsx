import '../../test/preloadLocales'
import { render, screen } from '@testing-library/react'
import { afterEach, expect, it } from 'vitest'
import { I18nProvider } from '../../contexts/I18nContext'
import LiveUpdatesNotice from './LiveUpdatesNotice'

afterEach(() => { localStorage.removeItem('odin-locale') })

it('shows the paused status in German', () => {
  localStorage.setItem('odin-locale', 'de')
  render(<I18nProvider localOnly><LiveUpdatesNotice paused /></I18nProvider>)
  expect(screen.getByRole('status')).toHaveTextContent('Live-Updates sind pausiert. ODIN stellt die Verbindung wieder her.')
})

it('keeps an empty, unstyled status region while live updates are available', () => {
  render(<LiveUpdatesNotice paused={false} />)
  const region = screen.getByRole('status')
  expect(region).toBeEmptyDOMElement()
  expect(region).not.toHaveAttribute('class')
})

it('fills the same status region when live updates pause, and empties it again', () => {
  const { rerender } = render(<LiveUpdatesNotice paused={false} />)
  const region = screen.getByRole('status')
  rerender(<LiveUpdatesNotice paused />)
  expect(screen.getByRole('status')).toBe(region)
  expect(region).toHaveTextContent('Live updates are paused. ODIN is reconnecting.')
  rerender(<LiveUpdatesNotice paused={false} />)
  expect(screen.getByRole('status')).toBe(region)
  expect(region).toBeEmptyDOMElement()
})
