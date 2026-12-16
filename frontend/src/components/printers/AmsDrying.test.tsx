import { cleanup, render, screen } from '@testing-library/react'
import { afterEach, expect, it } from 'vitest'
import AmsDrying from './AmsDrying'

afterEach(cleanup)
const unit = { unit: 0, minutes_left: null, target_temp_c: null, filament: null }

it.each([
  ['checking', 'Getting ready to dry', 'status'],
  ['cooling', 'Cooling after drying', 'status'],
  ['stopping', 'Stopping drying', 'status'],
  ['error', 'Drying fault. Check the AMS.', 'alert'],
  ['heat_out_of_control', 'The AMS cannot stop heating. Go to the printer now.', 'alert'],
] as const)('announces %s with the reported zone', (status, message, role) => {
  render(<AmsDrying units={[{ ...unit, status, label: 'Slots 1-4' }]} />)
  expect(screen.getByRole(role)).toHaveTextContent(`Slots 1-4 · ${message}`)
})

it.each([[200, ', 3 h 20 min left'], [60, ', 1 h left'], [5, ', 5 min left'], [0, ''], [null, '']] as const)(
  'shows reported drying time of %s minutes', (minutes_left, suffix) => {
    render(<AmsDrying units={[{ ...unit, status: 'drying', minutes_left }]} />)
    expect(screen.getByRole('status').textContent).toBe(`AMS 1 · Drying${suffix}`)
  })

it('shows only active units and labels the target temperature and filament', () => {
  render(<AmsDrying units={[{ ...unit, status: 'off' },
    { ...unit, unit: 1, status: 'drying', target_temp_c: 65, filament: 'PETG_CF' },
    { ...unit, unit: 2, status: 'error' }]} />)
  expect(screen.getByRole('status')).toHaveTextContent('AMS 2 · Drying · Target temperature 65 °C · PETG-CF')
  expect(screen.getByRole('alert')).toHaveTextContent('AMS 3 · Drying fault.')
  expect(screen.queryByText(/AMS 1/)).toBeNull()
})

it('leaves no line for an idle unit or missing reading', () => {
  const view = render(<AmsDrying units={[{ ...unit, status: 'off' }]} />)
  expect(view.container).toBeEmptyDOMElement()
  view.rerender(<AmsDrying />)
  expect(view.container).toBeEmptyDOMElement()
})
