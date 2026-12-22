import { useState } from 'react'
import { cleanup, fireEvent, render, screen } from '@testing-library/react'
import { afterEach, expect, it } from 'vitest'
import { emptyAttendedHours } from '../../utils/attendedHours'
import WeeklyHoursEditor from './WeeklyHoursEditor'

function Editor({ disabled = false }) {
  const [value, setValue] = useState(() => emptyAttendedHours().weekly)
  return <WeeklyHoursEditor idPrefix="schedule" value={value} disabled={disabled}
    onChange={days => setValue({ ...value, ...days })} />
}

afterEach(cleanup)
const add = () => fireEvent.click(screen.getByRole('button', { name: 'Add window for Monday' }))

it('adds and removes periods, toggles midnight and copies independent weekday values', () => {
  render(<Editor />)
  add()
  fireEvent.change(screen.getByLabelText('Monday window 1 start'), { target: { value: '08:00' } })
  fireEvent.click(screen.getByLabelText('Until midnight'))
  expect(screen.getByLabelText('Monday window 1 end')).toBeDisabled()
  fireEvent.click(screen.getByText('Copy to weekdays'))
  expect(screen.getByLabelText('Friday window 1 start')).toHaveValue('08:00')
  expect(screen.getByLabelText('Friday window 1 end')).toHaveValue('00:00')
  expect(screen.queryByLabelText('Saturday window 1 start')).toBeNull()
  fireEvent.click(screen.getAllByLabelText('Until midnight')[0])
  expect(screen.getByLabelText('Monday window 1 end')).toHaveValue('23:59')
  expect(screen.getByLabelText('Friday window 1 end')).toBeDisabled()
  fireEvent.click(screen.getByLabelText('Remove Monday window 1'))
  expect(screen.queryByLabelText('Monday window 1 start')).toBeNull()
})

it('limits each day to four windows', () => {
  render(<Editor />)
  for (let i = 0; i < 4; i++) add()
  expect(screen.getByLabelText('Monday window 4 end')).toBeEnabled()
  expect(screen.queryByLabelText('Add window for Monday')).toBeNull()
  expect(screen.getByLabelText('Add window for Tuesday')).toBeEnabled()
})

it('disables time fields and hides editing actions when disabled', () => {
  const view = render(<Editor />)
  add()
  view.rerender(<Editor disabled />)
  expect(screen.getByTestId('schedule-day-mon')).toContainElement(screen.getByLabelText('Monday window 1 start'))
  expect(screen.getByLabelText('Monday window 1 start')).toBeDisabled()
  expect(screen.getByLabelText('Monday window 1 end')).toBeDisabled()
  expect(screen.getByLabelText('Until midnight')).toBeDisabled()
  expect(screen.queryByRole('button')).toBeNull()
})
