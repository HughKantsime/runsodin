import { cleanup, fireEvent, render, screen } from '@testing-library/react'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { afterEach, expect, it, vi } from 'vitest'
import { CreateJobModal, EditJobModal } from './JobModals'
import JobRow from './JobRow'

afterEach(cleanup)
const job = { id: 21, item_name: 'Test job', status: 'pending', quantity: 1, priority: 3,
  colors_list: [], due_date: '2026-12-15T21:10:00', not_before: '2026-12-03T22:30:44' }

it.each(['create', 'edit'])('round trips each start preference on %s', action => {
  const client = new QueryClient()
  client.setQueryData(['config'], { farm_timezone_effective: { zone: 'America/New_York' } })
  const submit = vi.fn()
  const edit = action === 'edit'
  render(<QueryClientProvider client={client}>
    {edit ? <EditJobModal isOpen job={job} onClose={vi.fn()} onSubmit={submit} /> :
      <CreateJobModal isOpen onClose={vi.fn()} onSubmit={submit} />}
  </QueryClientProvider>)
  const mode = screen.getByLabelText('Start preference')
  const form = mode.closest('form')!
  const save = () => { fireEvent.submit(form); return submit.mock.lastCall![edit ? 1 : 0] }
  expect(mode).toHaveValue(edit ? 'after' : 'soon')
  if (edit) {
    expect(screen.getByLabelText(/Not before \(/)).toHaveValue('2026-12-03T17:30')
    expect(new FormData(form).get('jobInstant')).toBe('2026-12-03T22:30:44.000Z')
    const values = save()
    expect(values.due_date).toBe(job.due_date)
    expect(values).not.toHaveProperty('not_before')
  }
  fireEvent.change(mode, { target: { value: 'after' } })
  fireEvent.change(screen.getByLabelText(/Not before \(/), { target: { value: '2026-07-04T17:30' } })
  expect(save().not_before).toBe('2026-07-04T21:30:00.000Z')
  fireEvent.change(mode, { target: { value: 'soon' } })
  expect(save().not_before).toBeNull()
  fireEvent.change(mode, { target: { value: 'finish' } })
  const finish = screen.getByLabelText(/Finish by \(/)
  expect(finish).toBeInTheDocument()
  expect(screen.queryByLabelText(/Due Date/)).not.toBeInTheDocument()
  fireEvent.change(finish, { target: { value: '2026-12-12T17:30' } })
  const hold = screen.getByLabelText('Hold the start so it finishes then')
  expect(hold).not.toBeChecked()
  expect(save()).toMatchObject({ not_before: null, due_date: '2026-12-12T22:30:00.000Z' })
  fireEvent.click(hold)
  const values = save()
  expect(values).toMatchObject({ due_date: '2026-12-12T22:30:00.000Z', hold_start_until_due: true })
  expect(values).not.toHaveProperty('not_before')
})

it.each([null, job.not_before])('omits start fields from a notes-only edit with stored start %s', notBefore => {
  const client = new QueryClient()
  client.setQueryData(['config'], { farm_timezone_effective: { zone: 'America/New_York' } })
  const submit = vi.fn()
  const { container } = render(<QueryClientProvider client={client}>
    <EditJobModal isOpen job={{ ...job, not_before: notBefore }} onClose={vi.fn()} onSubmit={submit} />
  </QueryClientProvider>)
  fireEvent.change(container.querySelector('textarea')!, { target: { value: 'Updated notes' } })
  fireEvent.click(screen.getByRole('button', { name: 'Save Changes' }))
  const values = submit.mock.lastCall![1]
  expect(values.notes).toBe('Updated notes')
  expect(values).not.toHaveProperty('not_before')
  expect(values).not.toHaveProperty('hold_start_until_due')
})

it('shows the waiting time in the job row', () => {
  render(<table><tbody><JobRow job={{ ...job, waiting_reason: { code: 'scheduled_later', until: job.not_before } }}
    isSelected={false} onToggleSelect={vi.fn()} onAction={vi.fn()} /></tbody></table>)
  expect(screen.getByTestId('job-waiting-reason')).toHaveTextContent(/Set to start after .*\d\d:\d\d/)
})
