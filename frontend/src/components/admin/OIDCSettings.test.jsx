import { beforeEach, describe, expect, it, vi } from 'vitest'
import { fireEvent, render, screen, waitFor } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { oidc, orgs } from '../../api'
import OIDCSettings from './OIDCSettings'

const license = vi.hoisted(() => ({hasFeature: vi.fn()}))
vi.mock('../../LicenseContext', () => ({useLicense: () => license}))

vi.mock('../../api', () => ({
  oidc: { getConfig: vi.fn(), updateConfig: vi.fn() },
  orgs: { list: vi.fn() },
}))

describe('first-time SSO setup', () => {
  beforeEach(() => {
    vi.resetAllMocks()
    license.hasFeature.mockImplementation(feature => feature === 'user_groups')
    oidc.getConfig.mockResolvedValue({ configured: false })
    oidc.updateConfig.mockResolvedValue({ success: true })
    orgs.list.mockResolvedValue([])
  })

  it('shows viewer creation on Pro without offering or requesting organizations', async () => {
    license.hasFeature.mockImplementation(feature => feature === 'sso')
    oidc.getConfig.mockResolvedValue({default_group_id: 3})
    render(<OIDCSettings />)
    expect(await screen.findByText('New users are created as viewers')).toBeVisible()
    expect(screen.queryByLabelText('ODIN tenant for SSO users')).not.toBeInTheDocument()
    expect(screen.queryByRole('button', {name: 'Refresh tenant list'})).not.toBeInTheDocument()
    expect(orgs.list).not.toHaveBeenCalled()
    expect(screen.getByLabelText('Microsoft directory tenant ID')).toBeVisible()
    fireEvent.click(screen.getByRole('button', {name: 'Save configuration'}))
    await screen.findByText('Single sign-on configuration saved.')
    expect(oidc.updateConfig.mock.calls[0][0]).not.toHaveProperty('default_group_id')
  })

  it('explains empty tenants and refreshes without discarding unsaved settings', async () => {
    render(<OIDCSettings />)
    expect(await screen.findByText(/No organizations yet/)).toBeInTheDocument()
    fireEvent.change(screen.getByLabelText('OAuth client ID'), { target: { value: 'unsaved-client' } })
    orgs.list.mockResolvedValue([{ id: 3, name: 'Fixture School' }])
    fireEvent.click(screen.getByRole('button', { name: 'Refresh tenant list' }))
    expect(await screen.findByRole('option', { name: 'Fixture School' })).toBeInTheDocument()
    expect(screen.getByLabelText('OAuth client ID')).toHaveValue('unsaved-client')
    expect(screen.queryByText(/No organizations yet/)).not.toBeInTheDocument()
  })

  it('preserves loaded configuration if the tenant list fails and supports retry', async () => {
    oidc.getConfig.mockResolvedValue({ client_id: 'saved-client' })
    orgs.list.mockRejectedValueOnce(new Error('Tenant request failed'))
    render(<OIDCSettings />)
    expect(await screen.findByRole('alert')).toHaveTextContent('Unable to load tenants')
    expect(screen.getByLabelText('OAuth client ID')).toHaveValue('saved-client')
    fireEvent.click(screen.getByRole('button', { name: 'Refresh tenant list' }))
    expect(await screen.findByText(/No organizations yet/)).toBeInTheDocument()
    expect(screen.queryByRole('alert')).not.toBeInTheDocument()
  })

  it('does not offer saving defaults when configuration could not load', async () => {
    oidc.getConfig.mockRejectedValueOnce(new Error('Configuration request failed'))
    render(<OIDCSettings />)
    expect(await screen.findByRole('alert')).toHaveTextContent('Unable to load SSO configuration')
    expect(screen.queryByRole('button', { name: 'Save configuration' })).not.toBeInTheDocument()
    fireEvent.click(screen.getByRole('button', { name: 'Retry loading configuration' }))
    expect(await screen.findByRole('button', { name: 'Save configuration' })).toBeInTheDocument()
  })

  it('does not claim success when saved configuration remains missing', async () => {
    render(<OIDCSettings />)
    fireEvent.click(await screen.findByRole('button', { name: 'Save configuration' }))
    expect(await screen.findByRole('alert')).toHaveTextContent('not persisted')
    expect(screen.queryByText('Single sign-on configuration saved.')).not.toBeInTheDocument()
  })

  it('reloads persisted configuration before reporting success', async () => {
    render(<OIDCSettings />)
    fireEvent.change(await screen.findByLabelText('OAuth client ID'), { target: { value: 'new-client' } })
    oidc.getConfig.mockResolvedValue({ client_id: 'new-client', has_client_secret: true })
    fireEvent.click(screen.getByRole('button', { name: 'Save configuration' }))
    await waitFor(() => expect(oidc.updateConfig).toHaveBeenCalledWith(expect.objectContaining({ client_id: 'new-client' })))
    expect(await screen.findByRole('status')).toHaveTextContent('configuration saved')
    expect(screen.getByLabelText('OAuth client secret (configured)')).toHaveValue('')
  })

  it('saves ordered group rules and both sign-in choices', async () => {
    orgs.list.mockResolvedValue([{ id: 3, name: 'School' }])
    render(<OIDCSettings />)
    expect(await screen.findByLabelText('Group claim name')).toHaveValue('groups')
    fireEvent.change(screen.getByLabelText('Group claim name'), { target: { value: 'teams' } })
    const add = screen.getByRole('button', { name: 'Add rule' })
    fireEvent.click(add)
    fireEvent.change(screen.getByLabelText('Group value'), { target: { value: 'Staff' } })
    fireEvent.change(screen.getByLabelText('Organization'), { target: { value: '3' } })
    fireEvent.change(screen.getByLabelText('Role'), { target: { value: 'operator' } })
    fireEvent.click(add)
    fireEvent.change(screen.getAllByLabelText('Group value')[1], { target: { value: 'Guests' } })
    fireEvent.click(screen.getByRole('button', { name: 'Move rule 2 up' }))
    expect(screen.getAllByLabelText('Group value')[0]).toHaveValue('Guests')
    fireEvent.click(screen.getByRole('button', { name: 'Move rule 1 down' }))
    fireEvent.click(screen.getByRole('button', { name: 'Remove rule 2' }))
    fireEvent.click(screen.getByLabelText(/Only people in a listed group can sign in/))
    fireEvent.click(screen.getByLabelText(/Update roles at every sign-in/))
    fireEvent.click(screen.getByRole('button', { name: 'Save configuration' }))
    await waitFor(() => expect(oidc.updateConfig).toHaveBeenCalledWith(expect.objectContaining({
      group_mapping: { claim: 'teams', rules: [{ value: 'Staff', role: 'operator', group_id: 3 }],
        only_listed: true, update_roles: true },
    })))
  })

  it('drops the sign-in restriction with the last rule', async () => {
    oidc.getConfig.mockResolvedValue({ group_mapping: { claim: 'groups', only_listed: true, update_roles: false,
      rules: [{ value: 'Staff', role: 'operator', group_id: null }] } })
    render(<OIDCSettings />)
    const restrict = await screen.findByLabelText(/Only people in a listed group can sign in/)
    await waitFor(() => expect(restrict).toBeChecked())
    fireEvent.click(screen.getByRole('button', { name: 'Remove rule 1' }))
    expect(restrict).not.toBeChecked()
    expect(restrict).toBeDisabled()
  })

  it('keeps keyboard focus on the moved rule and offers role-only rules on Pro', async () => {
    license.hasFeature.mockImplementation(feature => feature === 'sso')
    const user = userEvent.setup()
    render(<OIDCSettings />)
    const add = await screen.findByRole('button', { name: 'Add rule' })
    add.focus()
    await user.keyboard('{Enter}')
    await waitFor(() => expect(screen.getByLabelText('Group value')).toHaveFocus())
    expect(screen.queryByLabelText('Organization')).toBeNull()
    await user.keyboard('Staff')
    add.focus()
    await user.keyboard('{Enter}')
    await waitFor(() => expect(screen.getAllByLabelText('Group value')[1]).toHaveFocus())
    await user.keyboard('Visitors')
    screen.getByRole('button', { name: 'Move rule 2 up' }).focus()
    await user.keyboard('{Enter}')
    await waitFor(() => expect(screen.getAllByLabelText('Group value')[0]).toHaveFocus())
    expect(screen.getAllByLabelText('Group value')[0]).toHaveValue('Visitors')
  })

  it('shows an unavailable organization without changing the saved rule', async () => {
    oidc.getConfig.mockResolvedValue({ group_mapping: { claim: 'groups', only_listed: true, update_roles: false,
      rules: [{ value: 'Staff', role: 'operator', group_id: 7 }] } })
    render(<OIDCSettings />)
    expect(await screen.findByRole('alert')).toHaveTextContent(/organization is no longer available/i)
    expect(screen.getByLabelText('Organization')).toHaveValue('7')
    expect(screen.queryByRole('option', { name: 'Admin' })).toBeNull()
  })
})
