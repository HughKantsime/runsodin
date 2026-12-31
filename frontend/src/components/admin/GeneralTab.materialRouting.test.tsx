// Filament routing (scheduler_material_mode): GET /api/config reports it, the select saves it on its own
// (PUT /api/config with only that key), and the blackout "Save Scheduling Settings" payload is unchanged.
import { cleanup, fireEvent, render, screen, waitFor } from '@testing-library/react'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { afterEach, expect, it, vi } from 'vitest'
import GeneralTab from './GeneralTab'
const api = vi.hoisted(() => ({ licensed: true, update: vi.fn(async (d: unknown) => d), config: {} as Record<string, unknown> }))
vi.mock('../../permissions', async original => ({ ...await original(), getCurrentUser: () => ({ role: 'admin', group_id: null }) }))
vi.mock('../../LicenseContext', () => ({ useLicense: () => ({ tier: api.licensed ? 'pro' : 'community', isPro: api.licensed, max_printers: null, max_users: null, hasFeature: (key: string) => api.licensed && ['attended_finish', 'auto_planning'].includes(key) }) }))
vi.mock('../../api', async importOriginal => ({ ...await importOriginal(), pricingConfig: { get: async () => ({}) }, users: { list: async () => [] },
  config: { get: async () => api.config, update: api.update, getRemoteAccess: vi.fn().mockResolvedValue({configured:false,url:null,check_url:null}), getNetwork: async () => ({}), testSpoolman: vi.fn() } }))
afterEach(() => { cleanup(); api.licensed = true; vi.clearAllMocks() })
function mount(fleet?: unknown[]) {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } })
  if (fleet) client.setQueryData(['sidebar-printers', null], fleet)
  client.setQueryData(['stats'], { printers: { total: 1 } })
  return render(<QueryClientProvider client={client}><GeneralTab /></QueryClientProvider>)
}

it('shows Require when the server sends no mode, and describes every option', async () => {
  api.config = { spoolman_url: '', blackout_start: '22:30', blackout_end: '05:30' }
  mount()
  const select = await screen.findByLabelText('Filament routing')
  expect(select).toHaveValue('require')
  expect(screen.getByText(/stays queued/)).toBeInTheDocument()
  expect(screen.getByText(/ranked ahead of colour matches/)).toBeInTheDocument()
  expect(screen.getByText(/ignores material and scores colour only/)).toBeInTheDocument()
})

it('shows the saved mode', async () => {
  api.config = { spoolman_url: '', blackout_start: '22:30', blackout_end: '05:30', scheduler_material_mode: 'prefer' }
  mount()
  await waitFor(() => expect(screen.getByLabelText('Filament routing')).toHaveValue('prefer'))
})

it('a change saves by itself with only the mode', async () => {
  api.config = { spoolman_url: '', blackout_start: '22:30', blackout_end: '05:30', scheduler_material_mode: 'require' }
  mount()
  const select = await screen.findByLabelText('Filament routing')
  fireEvent.change(select, { target: { value: 'off' } })
  await waitFor(() => expect(api.update).toHaveBeenCalledWith({ scheduler_material_mode: 'off' }))
  expect(api.update).toHaveBeenCalledTimes(1)
})

it('Save Scheduling Settings does not resend the mode', async () => {
  api.config = { spoolman_url: 'http://10.0.0.6:7912', spoolman_url_from_env: false, blackout_start: '22:30', blackout_end: '05:30', scheduler_material_mode: 'off' }
  mount()
  await screen.findByDisplayValue('http://10.0.0.6:7912')
  fireEvent.click(screen.getByRole('button', { name: /Save Scheduling Settings/ }))
  await waitFor(() => expect(api.update).toHaveBeenCalledWith({ spoolman_url: 'http://10.0.0.6:7912', blackout_start: '22:30', blackout_end: '05:30' }))
})

it('omits the retired H3C position setting for administrators', async () => {
  api.config = { scheduler_material_mode: 'prefer' }
  mount()
  await waitFor(() => expect(screen.getByLabelText('Filament routing')).toHaveValue('prefer'))
  expect(screen.queryByRole('checkbox', { name: /Allow H3C jobs/ })).not.toBeInTheDocument()
})

it('saves a whole-number wait between automatic starts and explains replay timing', async () => {
  api.config = { auto_dispatch_enabled: true, auto_start_gap_seconds: 120 }
  mount()
  const field = await screen.findByRole('spinbutton', { name: /Wait between automatic starts/ })
  await waitFor(() => expect(field).toHaveValue(120))
  expect(field).toHaveAccessibleDescription(/so they do not all heat together.*by hand are never delayed.*once a minute/)
  const save = screen.getByRole('button', { name: /Save Scheduling Settings/ })
  fireEvent.change(field, { target: { value: '1.5' } })
  expect(save).toBeDisabled()
  fireEvent.change(field, { target: { value: '0' } })
  fireEvent.click(save)
  await waitFor(() => expect(api.update).toHaveBeenCalledWith(expect.objectContaining({ auto_start_gap_seconds: 0 })))
})

it('explains why the start wait is inactive when automatic dispatch is off', async () => {
  api.config = { auto_dispatch_enabled: false, auto_start_gap_seconds: 30 }
  mount()
  const field = await screen.findByRole('spinbutton', { name: /Wait between automatic starts/ })
  await waitFor(() => expect(field).toHaveValue(30))
  expect(field).toBeDisabled()
  expect(field).toHaveAccessibleDescription(/Automatic dispatch is off/)
})

it('defaults to Queue order and saves Shortest job first with the scheduling settings', async () => {
  api.config = { blackout_start: '22:30', blackout_end: '05:30' }
  mount()
  const field = await screen.findByRole('combobox', { name: 'Job order' })
  await waitFor(() => expect(field).toBeEnabled())
  expect(field).toHaveDisplayValue('Queue order')
  expect(field).toHaveAccessibleDescription('Within the same priority, shorter prints go first. Jobs with no known print time go last. A job created more than two days ago goes ahead of shorter ones. Class (Education) jobs keep their own order.')
  fireEvent.change(field, { target: { value: 'shortest_first' } })
  expect(field).toHaveDisplayValue('Shortest job first')
  fireEvent.click(screen.getByRole('button', { name: /Save Scheduling Settings/ }))
  await waitFor(() => expect(api.update).toHaveBeenCalledWith(expect.objectContaining({ scheduler_job_order: 'shortest_first' })))
})

it('saves Finish when someone is there and links to the disabled hours', async () => {
  api.config = { attended_hours: { enabled: false } }
  mount()
  const field = await screen.findByRole('combobox', { name: 'Job order' })
  await waitFor(() => expect(field).toBeEnabled())
  expect(field.querySelectorAll('option')).toHaveLength(3)
  fireEvent.change(field, { target: { value: 'attended_finish' } })
  expect(field).toHaveDisplayValue('Finish when someone is there')
  expect(field).toHaveAccessibleDescription(/Among jobs with the same priority.*It never delays a start./)
  const link = screen.getByRole('link', { name: 'Set attended hours' })
  expect(link).toHaveAttribute('href', '#settings-attended-hours')
  expect(document.getElementById('settings-attended-hours')).toBeInTheDocument()
  fireEvent.click(screen.getByRole('button', { name: /Save Scheduling Settings/ }))
  await waitFor(() => expect(api.update).toHaveBeenCalledWith(expect.objectContaining({ scheduler_job_order: 'attended_finish' })))
})

it('keeps the saved choice after downgrade and allows switching back to queue order', async () => {
  api.licensed = false
  api.config = { scheduler_job_order: 'attended_finish', attended_hours: { enabled: true } }
  mount()
  const field = await screen.findByRole('combobox', { name: 'Job order' })
  await waitFor(() => expect(field).toHaveDisplayValue('Finish when someone is there'))
  expect(screen.getByRole('option', { name: 'Finish when someone is there' })).toBeDisabled()
  expect(field).toHaveAccessibleDescription(/Upgrade to Pro.*ODIN is using queue order/)
  expect(screen.queryByText(/Attended hours are off/)).toBeNull()
  fireEvent.change(field, { target: { value: 'queue' } })
  fireEvent.click(screen.getByRole('button', { name: /Save Scheduling Settings/ }))
  await waitFor(() => expect(api.update).toHaveBeenCalledWith(expect.objectContaining({ scheduler_job_order: 'queue' })))
})

it('leaves automatic planning off until saved and explains automatic starts', async () => {
  api.config = {}
  mount()
  const field = await screen.findByRole('switch', { name: 'Plan new jobs automatically' })
  await waitFor(() => expect(field).toBeEnabled())
  expect(field).not.toBeChecked()
  expect(field).toHaveAccessibleDescription(/every minute.*Run Scheduler.*without anyone pressing a button/)
  fireEvent.click(field)
  fireEvent.click(screen.getByRole('button', { name: /Save Scheduling Settings/ }))
  await waitFor(() => expect(api.update).toHaveBeenCalledWith(expect.objectContaining({ scheduler_auto_plan: true })))
})

it('starts the offline limit at 72 hours and saves only whole hours from 1 to 720', async () => {
  api.config = {}
  mount()
  const toggle = await screen.findByRole('switch', { name: 'Skip printers that have been offline for long' })
  await waitFor(() => expect(toggle).toBeEnabled())
  expect(toggle).not.toBeChecked()
  expect(toggle).toHaveAccessibleDescription('When on, the planner gives no new slots to a printer ODIN has not heard from for longer than this. Printers that never connected, printers behind a smart plug set to "Switch on before a print", and slots already planned are not affected. Set it longer than your longest planned shutdown.')
  expect(screen.queryByLabelText('Hours offline')).toBeNull()
  fireEvent.click(toggle)
  const hours = screen.getByRole('spinbutton', { name: 'Hours offline' })
  expect(hours).toHaveValue(72)
  const save = screen.getByRole('button', { name: /Save Scheduling Settings/ })
  for (const value of ['', '0', '721', '1.5']) {
    fireEvent.change(hours, { target: { value } })
    expect(save).toBeDisabled()
  }
  fireEvent.change(hours, { target: { value: '1' } })
  expect(save).toBeEnabled()
  fireEvent.change(hours, { target: { value: '720' } })
  fireEvent.click(save)
  await waitFor(() => expect(api.update).toHaveBeenCalledWith(expect.objectContaining({ scheduler_skip_offline_hours: 720 })))
})

it('loads a saved offline limit and sends zero when switched off', async () => {
  api.config = { scheduler_skip_offline_hours: 48 }
  mount()
  expect(await screen.findByLabelText('Hours offline')).toHaveValue(48)
  fireEvent.click(screen.getByRole('switch', { name: /Skip printers/ }))
  expect(screen.queryByLabelText('Hours offline')).toBeNull()
  fireEvent.click(screen.getByRole('button', { name: /Save Scheduling Settings/ }))
  await waitFor(() => expect(api.update).toHaveBeenCalledWith(expect.objectContaining({ scheduler_skip_offline_hours: 0 })))
})

it('links to the upgrade and allows turning off the saved choice after a downgrade', async () => {
  api.licensed = false
  api.config = { scheduler_auto_plan: true }
  mount()
  const field = await screen.findByRole('switch', { name: 'Plan new jobs automatically' })
  await waitFor(() => expect(field).toBeChecked())
  expect(field).toHaveAccessibleDescription(/Upgrade to Pro.*paused/)
  fireEvent.click(field)
  expect(field).toBeDisabled()
  fireEvent.click(screen.getByRole('button', { name: /Save Scheduling Settings/ }))
  await waitFor(() => expect(api.update).toHaveBeenCalledWith(expect.objectContaining({ scheduler_auto_plan: false })))
})

it('saves idle starts separately from automatic planning', async () => {
  api.licensed = false
  api.config = { auto_dispatch_enabled: true }
  mount()
  const field = await screen.findByRole('switch', { name: 'Start planned jobs on printers that are already idle' })
  await waitFor(() => expect(field).toBeEnabled())
  expect(field).not.toBeChecked()
  expect(field).toHaveAccessibleDescription(/wait for a clear plate.*last 12 hours.*nothing has printed since/)
  expect(field).toHaveAccessibleDescription(/OctoPrint when job sending is enabled and PrusaLink when the printer offers the newer file interface/)
  fireEvent.click(field)
  fireEvent.click(screen.getByRole('button', { name: /Save Scheduling Settings/ }))
  await waitFor(() => expect(api.update).toHaveBeenCalledWith(expect.objectContaining({ idle_start: true })))
  expect(api.update.mock.calls[0][0]).not.toHaveProperty('scheduler_auto_plan')
})

it('keeps the saved idle start preference when automatic sending is off', async () => {
  api.config = { auto_dispatch_enabled: false, idle_start: true }
  mount()
  const field = await screen.findByRole('switch', { name: 'Start planned jobs on printers that are already idle' })
  await waitFor(() => expect(field).toBeChecked())
  expect(field).toBeEnabled()
  fireEvent.click(screen.getByRole('button', { name: /Save Scheduling Settings/ }))
  await waitFor(() => expect(api.update).toHaveBeenCalled())
  expect(api.update.mock.calls[0][0]).not.toHaveProperty('idle_start')
})

it('allows turning off saved idle starts while automatic sending is off', async () => {
  api.config = { auto_dispatch_enabled: false, idle_start: true }
  mount()
  const field = await screen.findByRole('switch', { name: 'Start planned jobs on printers that are already idle' })
  await waitFor(() => expect(field).toBeChecked())
  fireEvent.click(field)
  expect(field).not.toBeChecked()
  expect(field).toBeDisabled()
  expect(field).toHaveAccessibleDescription(/Turn on automatic sending first\./)
  fireEvent.click(screen.getByRole('button', { name: /Save Scheduling Settings/ }))
  await waitFor(() => expect(api.update).toHaveBeenCalledWith(expect.objectContaining({ idle_start: false })))
})

it('saves only the Experimental AMS start setting and explains the heater', async () => {
  api.config = {}
  mount()
  const toggle = await screen.findByRole('checkbox', { name: 'Allow starting AMS drying (Experimental)' })
  await waitFor(() => expect(toggle).toBeEnabled())
  expect(toggle).not.toBeChecked()
  expect(toggle).toHaveAccessibleDescription(/turns on a heater/)
  fireEvent.click(toggle)
  await waitFor(() => expect(api.update).toHaveBeenCalledWith({ allow_ams_drying_start: true }))
  await waitFor(() => expect(toggle).toBeChecked())
})

it('defaults real print times to off and saves the choice independently', async () => {
  api.config = {}
  mount()
  const field = await screen.findByRole('switch', { name: 'Plan with real print times' })
  await waitFor(() => expect(field).toBeEnabled())
  expect(field).not.toBeChecked()
  expect(field).toHaveAccessibleDescription("ODIN compares each printer's last prints with their estimates and adjusts planned end times. A printer needs 8 finished single-copy prints with an estimate of 10 minutes or more first.")
  fireEvent.click(field)
  fireEvent.click(screen.getByRole('button', { name: /Save Scheduling Settings/ }))
  await waitFor(() => expect(api.update).toHaveBeenCalledWith(expect.objectContaining({ scheduler_real_print_times: true })))
  expect(api.update.mock.calls[0][0]).not.toHaveProperty('scheduler_auto_plan')
})

it('lets a downgraded farm turn off real print times', async () => {
  api.licensed = false
  api.config = { scheduler_real_print_times: true }
  mount()
  const field = await screen.findByRole('switch', { name: 'Plan with real print times' })
  await waitFor(() => expect(field).toBeChecked())
  expect(field).toHaveAccessibleDescription(/Upgrade to Pro.*original estimates/)
  fireEvent.click(field)
  expect(field).toBeDisabled()
  fireEvent.click(screen.getByRole('button', { name: /Save Scheduling Settings/ }))
  await waitFor(() => expect(api.update).toHaveBeenCalledWith(expect.objectContaining({ scheduler_real_print_times: false })))
})

it('starts with drop folders off and saves the switch alone', async () => {
  api.config = {}
  mount()
  const toggle = await screen.findByRole('checkbox', { name: 'Drop folders' })
  await waitFor(() => expect(toggle).toBeEnabled())
  expect(toggle).not.toBeChecked()
  expect(toggle).toHaveAccessibleDescription(/leaves the files in place/)
  fireEvent.click(toggle)
  await waitFor(() => expect(toggle).toBeChecked())
  expect(api.update).toHaveBeenCalledWith({ drop_folders: true })
})


it('confirms only when enabling sending and keeps unsaved scheduling edits on cancel', async () => {
  api.config = { auto_dispatch_enabled: false }
  mount([{ is_active: true, wait_for_plate_clear: false }, { is_active: false, wait_for_plate_clear: false },
    { is_active: true, wait_for_plate_clear: true }])
  const toggle = screen.getByRole('switch', { name: 'Send planned jobs automatically' })
  await waitFor(() => expect(toggle).toBeEnabled())
  expect(toggle).not.toBeChecked()
  const idle = screen.getByRole('switch', { name: /already idle/ })
  const gap = screen.getByRole('spinbutton', { name: /Wait between automatic starts/ })
  expect(idle).toBeDisabled()
  expect(gap).toBeDisabled()
  fireEvent.click(toggle)
  expect(idle).toBeEnabled()
  expect(gap).toBeEnabled()
  fireEvent.click(idle)
  fireEvent.change(gap, { target: { value: '90' } })
  const save = screen.getByRole('button', { name: /Save Scheduling Settings/ })
  expect(screen.queryByRole('alertdialog')).toBeNull()
  fireEvent.click(save)
  expect(screen.getByRole('alertdialog')).toHaveTextContent('Send planned jobs automatically?')
  expect(screen.getByText(/Nothing starts right now/)).toBeVisible()
  expect(screen.getByText(/even if the finished part is still on the plate/)).toBeVisible()
  expect(screen.getByText('1 active printer does not wait for a cleared plate.')).toBeVisible()
  fireEvent.click(screen.getByRole('button', { name: 'Cancel' }))
  expect(api.update).not.toHaveBeenCalled()
  expect(idle).toBeChecked()
  expect(gap).toHaveValue(90)
  fireEvent.click(save)
  fireEvent.click(screen.getByRole('button', { name: 'Turn on' }))
  await waitFor(() => expect(api.update).toHaveBeenCalledWith(expect.objectContaining({
    auto_dispatch_enabled: true, idle_start: true, auto_start_gap_seconds: 90,
  })))
  expect(api.update).toHaveBeenCalledTimes(1)
})

it('shows effective sending and turns it off without confirmation', async () => {
  api.config = { auto_dispatch_enabled: true }
  mount()
  const toggle = screen.getByRole('switch', { name: 'Send planned jobs automatically' })
  await waitFor(() => expect(toggle).toBeChecked())
  fireEvent.click(toggle)
  expect(screen.getByRole('spinbutton', { name: /Wait between automatic starts/ })).toBeDisabled()
  fireEvent.click(screen.getByRole('button', { name: /Save Scheduling Settings/ }))
  expect(screen.queryByRole('alertdialog')).toBeNull()
  await waitFor(() => expect(api.update).toHaveBeenCalledWith(expect.objectContaining({ auto_dispatch_enabled: false })))
})

it('turns sending off although the wait field holds a half-typed value', async () => {
  api.config = { auto_dispatch_enabled: true, auto_start_gap_seconds: 30 }
  mount()
  const toggle = screen.getByRole('switch', { name: 'Send planned jobs automatically' })
  await waitFor(() => expect(toggle).toBeChecked())
  const save = screen.getByRole('button', { name: /Save Scheduling Settings/ })
  fireEvent.change(screen.getByRole('spinbutton', { name: /Wait between automatic starts/ }), { target: { value: '' } })
  expect(save).toBeDisabled()
  fireEvent.click(toggle)
  fireEvent.click(save)
  await waitFor(() => expect(api.update).toHaveBeenCalledWith(expect.objectContaining({ auto_dispatch_enabled: false })))
  expect(api.update.mock.calls[0][0]).not.toHaveProperty('auto_start_gap_seconds')
})

it.each([undefined, 0, 2])('shows the affected fleet count only when available and positive (%s)', async count => {
  api.config = { auto_dispatch_enabled: false }
  mount(count === undefined ? undefined : Array(count).fill({ is_active: true, wait_for_plate_clear: false }))
  const toggle = screen.getByRole('switch', { name: 'Send planned jobs automatically' })
  await waitFor(() => expect(toggle).toBeEnabled())
  fireEvent.click(toggle)
  fireEvent.click(screen.getByRole('button', { name: /Save Scheduling Settings/ }))
  const dialog = screen.getByRole('alertdialog')
  if (count) expect(dialog).toHaveTextContent('2 active printers do not wait for a cleared plate.')
  else expect(dialog).not.toHaveTextContent(/active printer/)
})
