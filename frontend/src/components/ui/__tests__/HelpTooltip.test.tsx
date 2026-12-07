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

it.each([14, 16])('keeps the %ipx Help icon inline with a visible keyboard focus style', size => {
  render(<HelpTooltip text="Print settings" size={size} />)
  const trigger = screen.getByRole('button', { name: 'Help' })
  expect(trigger.querySelector('svg')).toHaveAttribute('width', String(size))
  expect(trigger.querySelector('svg')).toHaveAttribute('height', String(size))
  expect(trigger.className).not.toMatch(/(?:^|\s)(?:p[xy]?|min-[wh])-/)
  expect(trigger).toHaveClass('focus-visible:outline-2')
})
