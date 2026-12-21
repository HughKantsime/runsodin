import { cleanup, render, screen } from '@testing-library/react'
import { afterEach, expect, test } from 'vitest'
import SlotTile from './SlotTile'

afterEach(cleanup)

test.each(['full', 'compact'] as const)('a %s runout tile hides the old colour and balance', variant => {
  const slot = { slot_number: 2, filament_type: 'PLA', color_hex: '6558B1', color: 'Purple',
    catalogue_name: 'Purple PLA', remaining_weight: 350, device_status: 'runout' as const }
  const { container } = render(<SlotTile variant={variant} apiType="moonraker" slot={slot} />)
  expect(container.firstChild).toHaveAttribute('data-slot-state', 'runout')
  expect(screen.getByText('Ran out')).toBeVisible()
  expect(screen.getByText('Last loaded: PLA')).toBeVisible()
  expect(container.querySelector('.f-swatch')).toBeNull()
  expect(container).not.toHaveTextContent(/Purple|350/)
})
