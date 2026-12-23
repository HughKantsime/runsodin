import '../../test/preloadLocales'
import { I18nProvider } from '../../contexts/I18nContext'
import React from 'react'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { act, cleanup, fireEvent, render, screen, waitFor } from '@testing-library/react'
import { afterEach, beforeEach, expect, it, vi } from 'vitest'
import { timelapses } from '../../api/cameras'
import { RequestFallback } from '../../i18n/requestError'
import ClassroomManager from './ClassroomManager'
import ClassesPanel from './ClassesPanel'
import StudentPortfolio from './StudentPortfolio'
import AssignmentForm from './AssignmentForm'
const api = vi.hoisted(() => ({ list: vi.fn(), create: vi.fn(), update: vi.fn(), roster: vi.fn(), assignments: vi.fn(), save: vi.fn(), portfolio: vi.fn(), link: vi.fn(), assess: vi.fn(), printers: vi.fn(), canDo: vi.fn(), check: vi.fn() }))
vi.mock('../../api/educationClasses', () => ({ educationClasses: api }))
vi.mock('../../api', () => ({
  timelapses: { checkMedia: api.check },
  education: { listCenterPrinters: api.printers },
  classroom: { status: async () => ({ connected: false, state: 'new_state', client_id: '', allowed_domains: '' }) },
}))
vi.mock('../../permissions', () => ({ canDo: api.canDo }))
let client: QueryClient
const cls = { id: 'c1', cost_center_id: 7, title: 'Design', term: 'Fall', state: 'active', revision: 1, can_manage: true, can_submit: false }
const assignment = { id: 'a1', class_id: 'c1', title: 'Gear', brief: 'Make a gear', due_at: null, max_print_seconds: 1200, max_material_grams: 30, submission_quota: 2, allowed_materials: ['PLA'], auto_printer_ids: [], auto_print_seconds: null, auto_material_grams: null, state: 'active', revision: 1 }
const item = { submission_id: 14, item_name: 'My gear', student_username: 'Student', class_title: 'Design', term: 'Fall', assignment_title: 'Gear', assignment_id: 'a1', cost_center_id: 7, status: 'submitted', lifecycle_revision: 1, feedback: 'Good fit', grade: 'A', learning_status: 'complete', assessment_revision: 2, thumbnail_url: '/api/education/classes/portfolio/14/thumbnail', timelapse_ids: [8] }
beforeEach(() => {
  vi.clearAllMocks(); api.canDo.mockReturnValue(true)
  client = new QueryClient({ defaultOptions: { queries: { retry: false }, mutations: { retry: false } } })
  api.list.mockResolvedValue({ items: [cls], next_offset: null }); api.roster.mockResolvedValue({ items: [{ user_id: 2, username: 'Teacher', role: 'manager' }] })
  api.assignments.mockResolvedValue({ items: [assignment], next_offset: null }); api.portfolio.mockResolvedValue({ items: [item], next_offset: null })
  api.printers.mockResolvedValue({ items: [{ printer_id: 9, name: 'Lab printer', state: 'active' }], next_cursor: null })
  api.save.mockResolvedValue(assignment); api.assess.mockResolvedValue({}); api.link.mockResolvedValue({ linked: true, auto_approval: 'manual_review' })
})
afterEach(() => { cleanup(); client.clear(); vi.unstubAllGlobals() })
function mount(element: React.ReactElement) { return render(<QueryClientProvider client={client}>{element}</QueryClientProvider>) }
async function choose() {
  await screen.findByRole('option', { name: 'Design · Fall' }); fireEvent.change(screen.getByLabelText('Select class'), { target: { value: 'c1' } })
  await screen.findByRole('option', { name: 'Gear' }); fireEvent.change(screen.getByLabelText('Select assignment'), { target: { value: 'a1' } })
}
it('shows instructor roster and saves feedback with the displayed revision', async () => {
  mount(<ClassesPanel audience="teacher" managedCenters={[]} />); await choose()
  expect(await screen.findByText('Teacher · Instructor')).toBeInTheDocument()
  expect(screen.getByText(/20 minutes/)).toBeInTheDocument()
  expect(await screen.findByLabelText('Grade')).toHaveValue('A')
  fireEvent.change(screen.getByLabelText('Grade'), { target: { value: 'B' } }); fireEvent.click(screen.getByRole('button', { name: 'Save assessment' }))
  await waitFor(() => expect(api.assess).toHaveBeenCalledWith('a1', item, expect.objectContaining({ grade: 'B' })))
})
it('shows private student feedback and timelapse without grading controls', async () => {
  mount(<StudentPortfolio audience="student" />)
  expect(await screen.findByText('Student · Print: submitted · Assessment: complete')).toBeVisible()
  expect(await screen.findByText('Grade: A')).toBeInTheDocument(); expect(screen.getByText('Good fit')).toBeInTheDocument()
  expect(screen.queryByRole('button', { name: 'Save assessment' })).not.toBeInTheDocument()
  fireEvent.click(screen.getByRole('button', { name: 'Watch timelapse 8' })); expect(document.querySelector('video')).toHaveAttribute('src', '/api/timelapses/8/stream')
  fireEvent.error(screen.getByAltText('Preview of My gear')); expect(screen.getByText('Thumbnail unavailable')).toBeInTheDocument()
})
async function watchRecording() {
  api.portfolio.mockResolvedValueOnce({ items: [{ ...item, timelapse_ids: [8, 9] }], next_offset: null })
  const { container } = mount(<StudentPortfolio audience="student" />)
  fireEvent.click(await screen.findByText('Watch timelapse 8'))
  return container.querySelector('video')!
}
it('retries the same portfolio stream once and keeps the student fallback', async () => {
  api.check.mockResolvedValueOnce(undefined).mockResolvedValueOnce(undefined)
  const first = await watchRecording()
  await act(async () => { fireEvent.error(first) })
  expect(api.check).toHaveBeenCalledExactlyOnceWith(8, expect.any(AbortSignal), undefined, 'stream')
  const retry = document.querySelector('video')!
  expect(retry).not.toBe(first)
  expect(retry).toHaveAttribute('src', '/api/timelapses/8/stream')
  expect(screen.queryByRole('alert')).toBeNull()
  fireEvent.error(retry)
  expect(await screen.findByRole('alert')).toHaveTextContent('Timelapse unavailable.')
  expect(document.querySelector('video')).toBe(retry)
})
it.each(['403', 'network failure'])('keeps the portfolio access explanation after a %s', async failure => {
  const fetch = vi.fn()
  if (failure === '403') fetch.mockResolvedValue(new Response(null, { status: 403 }))
  else fetch.mockRejectedValue(new TypeError('Failed to fetch'))
  vi.stubGlobal('fetch', fetch)
  api.check.mockImplementationOnce(timelapses.checkMedia)
  fireEvent.error(await watchRecording())
  expect(await screen.findByRole('alert')).toHaveTextContent('Timelapse unavailable. Access and recording provenance are checked when playing.')
  expect(screen.queryByText(/Failed to fetch|Media unavailable/)).toBeNull()
  expect(fetch).toHaveBeenCalledExactlyOnceWith('/api/timelapses/8/stream', expect.objectContaining({ method: 'HEAD' }))
})
it.each([8, 9])('clears the busy message and starts a fresh player when choosing recording %i', async id => {
  const busy = 'This recording is busy right now. Try again in a moment.'
  api.check.mockRejectedValueOnce(new RequestFallback(t => t('tl.busy'), 'busy'))
  const first = await watchRecording()
  fireEvent.error(first)
  expect(await screen.findByRole('alert')).toHaveTextContent(busy)
  expect(document.querySelector('video')).toBe(first)
  fireEvent.click(screen.getByText(`Watch timelapse ${id}`))
  expect(screen.queryByRole('alert')).toBeNull()
  expect(document.querySelector('video')).not.toBe(first)
  expect(document.querySelector('video')).toHaveAttribute('src', `/api/timelapses/${id}/stream`)
})
it.each(['Close video', 'Watch timelapse 9'])('%s aborts the pending portfolio check', async action => {
  let finish!: () => void
  api.check.mockImplementationOnce(() => new Promise<void>(resolve => { finish = resolve }))
  fireEvent.error(await watchRecording())
  const signal = api.check.mock.calls[0][1]
  expect(signal.aborted).toBe(false)
  fireEvent.click(screen.getByText(action))
  expect(signal.aborted).toBe(true)
  const current = document.querySelector('video')
  if (action === 'Close video') expect(current).toBeNull()
  else expect(current).toHaveAttribute('src', '/api/timelapses/9/stream')
  await act(async () => finish())
  expect(document.querySelector('video')).toBe(current)
  expect(screen.queryByRole('alert')).toBeNull()
})
it.each([false, true])('links own pending work and handles refusal: %s', async refusal => {
  api.list.mockResolvedValue({ items: [{ ...cls, can_manage: false, can_submit: true }], next_offset: null })
  api.portfolio.mockImplementation((id?: string) => Promise.resolve({ items: id ? [] : [{ ...item, assignment_id: null }], next_offset: null }))
  if (refusal) api.link.mockRejectedValue(new Error('Assignment submission quota reached'))
  mount(<ClassesPanel audience="student" managedCenters={[]} />); await choose(); await screen.findByRole('option', { name: 'My gear' })
  expect(screen.queryByRole('button', { name: 'New assignment' })).not.toBeInTheDocument()
  fireEvent.change(screen.getByLabelText('Pending print for assignment'), { target: { value: '14' } }); fireEvent.click(screen.getByRole('button', { name: 'Link to assignment' }))
  if (refusal) expect(await screen.findByRole('alert')).toHaveTextContent('quota reached')
  else expect(await screen.findByText('Linked. Status: pending review.')).toBeInTheDocument()
  expect(api.link).toHaveBeenCalledWith('a1', 14, 1)
})
it.each([
  ['approved', 'Linked and approved for printing.'], ['pending', 'Linked and approved for printing.'],
  ['scheduled', 'Linked and approved for printing.'], ['printing', 'Linked and approved for printing.'],
  ['completed', 'Linked and approved for printing.'], ['failed', 'Linked. Status: failed.'],
  ['cancelled', 'Linked. Status: cancelled.'], ['rejected', 'Linked. Status: rejected.'],
  ['needs_revision', 'Linked. Status: needs revision.'], ['submitted', 'Linked. Status: pending review.'],
  ['manual_review', 'Linked. Status: pending review.'], ['review_unavailable', 'Linked. Status: pending review.'],
  ['pending_review', 'Linked. Status: pending review.'], ['NEW_state', 'Linked. Status: NEW state.'],
])('shows the correct link message for %s', async (status, message) => {
  api.list.mockResolvedValue({ items: [{ ...cls, can_manage: false, can_submit: true }], next_offset: null })
  api.portfolio.mockImplementation((id?: string) => Promise.resolve({ items: id ? [] : [{ ...item, assignment_id: null }], next_offset: null }))
  api.link.mockResolvedValue({ linked: true, auto_approval: status })
  mount(<ClassesPanel audience="student" managedCenters={[]} />); await choose()
  await screen.findByRole('option', { name: 'My gear' })
  fireEvent.change(screen.getByLabelText('Pending print for assignment'), { target: { value: '14' } })
  fireEvent.click(screen.getByRole('button', { name: 'Link to assignment' }))
  expect(await screen.findByRole('status')).toHaveTextContent(message)
})
it('saves explicit units and a complete auto-approval rule', async () => {
  const saved = vi.fn(); mount(<AssignmentForm classId="c1" centerId={7} audience="teacher" onSaved={saved} onCancel={() => {}} />)
  for (const [label, value] of [['Assignment title', 'Gear'], ['Maximum minutes per print', '20'], ['Submissions per student', '2']]) fireEvent.change(screen.getByLabelText(label), { target: { value } })
  fireEvent.click(screen.getByLabelText('Auto-approve eligible submissions'))
  fireEvent.change(screen.getByLabelText('Auto-approve at most minutes'), { target: { value: '10' } }); fireEvent.change(screen.getByLabelText('Auto-approve at most grams'), { target: { value: '20' } })
  fireEvent.click(await screen.findByLabelText('Lab printer')); fireEvent.click(screen.getByRole('button', { name: 'Save assignment' }))
  await waitFor(() => expect(saved).toHaveBeenCalled())
  expect(api.save).toHaveBeenCalledWith('c1', expect.objectContaining({ max_print_seconds: 1200, auto_print_seconds: 600, auto_material_grams: 20, auto_printer_ids: [9], submission_quota: 2 }), undefined)
})
it('handles portfolio errors and pagination', async () => {
  api.portfolio.mockRejectedValueOnce(new Error('Unavailable')); mount(<StudentPortfolio audience="student" />)
  expect(await screen.findByRole('alert')).toHaveTextContent('Unable to load portfolio')
  api.portfolio.mockResolvedValueOnce({ items: [item], next_offset: 30 }).mockResolvedValue({ items: [], next_offset: null })
  fireEvent.click(screen.getByText('Retry')); await screen.findByText('Grade: A'); fireEvent.click(screen.getByText('More submissions'))
  await waitFor(() => expect(api.portfolio).toHaveBeenCalledWith(undefined, 30))
})
it('hides writes when the permission matrix denies them', async () => {
  api.canDo.mockReturnValue(false); mount(<ClassesPanel audience="teacher" managedCenters={[]} />); await choose()
  expect(screen.queryByRole('button', { name: 'New assignment' })).not.toBeInTheDocument(); expect(screen.queryByRole('button', { name: 'Save assessment' })).not.toBeInTheDocument()
})

it('keeps small assignment weight limits in the selected language', async () => {
  api.assignments.mockResolvedValue({ items: [{ ...assignment, max_material_grams: 0.0004 }], next_offset: null })
  localStorage.setItem('odin-locale', 'de')
  mount(<I18nProvider localOnly><ClassesPanel audience="teacher" managedCenters={[]} /></I18nProvider>)
  localStorage.removeItem('odin-locale')
  await screen.findByRole('option', { name: 'Design · Fall' })
  fireEvent.change(screen.getByLabelText('Klasse auswählen'), { target: { value: 'c1' } })
  await screen.findByRole('option', { name: 'Gear' })
  fireEvent.change(screen.getByLabelText('Aufgabe auswählen'), { target: { value: 'a1' } })
  expect(screen.getByText(/0,0004 g/)).toBeVisible()
})

it('shows an unfamiliar disconnected Classroom state as not connected', async () => {
  mount(<ClassroomManager centers={[]} />)
  expect(await screen.findByText('Not connected')).toBeVisible()
})
