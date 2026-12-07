import { fireEvent, render, screen, within } from '@testing-library/react'
import { expect, it } from 'vitest'
import HelpTooltip from '../HelpTooltip'

it('opens the documentation link from Help and closes it on a second press', () => {
  render(<HelpTooltip text="Print settings" docsPath="/features/printing" />)
  const help = screen.getByRole('button', { name: 'Help' })
  fireEvent.click(help)
  expect(within(screen.getByRole('tooltip')).getByRole('link', { name: 'Learn more' }))
    .toHaveAttribute('href', 'https://docs.runsodin.com/features/printing')
  fireEvent.click(help)
  expect(screen.queryByRole('tooltip')).toBeNull()
})
