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

it('renders nothing while live updates are available', () => {
  const { container } = render(<LiveUpdatesNotice paused={false} />)
  expect(container).toBeEmptyDOMElement()
})
