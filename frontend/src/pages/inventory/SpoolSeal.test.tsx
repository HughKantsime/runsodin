import { cleanup, fireEvent, render, screen, within, waitFor } from '@testing-library/react'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { MemoryRouter } from 'react-router-dom'
import { afterEach, expect, it, vi } from 'vitest'
import { clearSensitiveBrowserState, refreshPermissions } from '../../permissions'
import Spools from './Spools'
import fixture from '../../test-fixtures/cert-C-spools-wire.json'

afterEach(async () => {
  cleanup()
  await clearSensitiveBrowserState()
  vi.unstubAllGlobals()
})

async function showInventory(role: string, sealed: boolean, orgWriteAllowed?: boolean, possibleSealed: number[] = []) {
  const spool = { ...fixture.spools[0], sealed, org_write_allowed: orgWriteAllowed }
  const request = vi.fn(async (url: string, options?: RequestInit) => {
    if (url === '/api/permissions') return Response.json({ action_access: {
      'spools.edit': ['operator'], 'spools.delete': ['operator'],
    } })
    if (url.startsWith('/api/spools/rfid-onboarding/' + spool.id + '/merge')) {
      possibleSealed = []
      return Response.json({ spool_id: 42, archived_spool_id: spool.id })
    }
    if (url.startsWith('/api/spools/rfid-onboarding')) return Response.json([{
      spool_id: spool.id, outcome: 'created', possible_duplicate_spool_ids: possibleSealed,
    }])
    if (url === '/api/spools/' + spool.id + '/seal') {
      spool.sealed = options?.method === 'POST'
      return Response.json({ sealed: spool.sealed })
    }
    if (url.startsWith('/api/spools/labels/designs')) return Response.json({
      designs: [{ id: 'medium', name: 'Medium', builtin: true }], org_id: null,
    })
    if (url.startsWith('/api/spools?')) return Response.json([spool])
    return Response.json([])
  })
  vi.stubGlobal('fetch', request)
  await refreshPermissions(Response.json({ id: 3, role, username: role }))
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } })
  render(<QueryClientProvider client={client}><MemoryRouter><Spools /></MemoryRouter></QueryClientProvider>)
  await screen.findByText(spool.qr_code)
  return request
}

it('an editor can mark a shelf spool sealed and opened on its card', async () => {
  const request = await showInventory('operator', false, true)
  fireEvent.click(screen.getByRole('button', { name: 'Mark as sealed' }))
  expect(await screen.findByText('Sealed', { selector: 'p' })).toBeInTheDocument()
  expect(request).toHaveBeenCalledWith('/api/spools/1/seal', expect.objectContaining({ method: 'POST' }))
  fireEvent.click(screen.getByRole('button', { name: 'Mark as opened' }))
  await screen.findByRole('button', { name: 'Mark as sealed' })
  expect(request).toHaveBeenCalledWith('/api/spools/1/seal', expect.objectContaining({ method: 'DELETE' }))
  expect(screen.queryByText('Sealed', { selector: 'p' })).toBeNull()
})

it('a viewer can see that a spool is sealed and has no action to change it', async () => {
  await showInventory('viewer', true, true)
  expect(screen.getByText('Sealed', { selector: 'p' })).toBeInTheDocument()
  expect(screen.queryByRole('button', { name: /Mark as (opened|sealed)/ })).toBeNull()
})

it.each([true, false])('an editor cannot change the seal on a shared read-only spool (sealed=%s)', async sealed => {
  await showInventory('operator', sealed, false)
  expect(screen.queryByRole('button', { name: /Mark as (opened|sealed)/ })).toBeNull()
})

const sharedNotice = 'Shared spool. A platform administrator can edit or archive it.'

it('an editor can operate a shared spool and sees who can edit or archive it', async () => {
  await showInventory('operator', false, false)
  expect(screen.queryByTitle('Edit spool')).toBeNull()
  expect(screen.queryByTitle('Archive')).toBeNull()
  expect(screen.getByText(sharedNotice)).toBeInTheDocument()
  for (const title of ['Load into printer', 'Record usage', 'Log drying session']) {
    expect(screen.getByTitle(title)).toBeInTheDocument()
  }
  expect(screen.getByRole('link', { name: 'Print label for Test PETG' })).toBeInTheDocument()
})

it.each([true, undefined])('an editor sees Edit and Archive when org_write_allowed is %s', async allowed => {
  await showInventory('operator', false, allowed)
  expect(screen.getByTitle('Edit spool')).toBeInTheDocument()
  expect(screen.getByTitle('Archive')).toBeInTheDocument()
  expect(screen.queryByText(sharedNotice)).toBeNull()
})

it('a viewer can print a shared spool label without seeing change actions or the editor notice', async () => {
  await showInventory('viewer', false, false)
  for (const title of ['Edit spool', 'Archive', 'Load into printer', 'Unload from printer', 'Record usage', 'Log drying session']) {
    expect(screen.queryByTitle(title)).toBeNull()
  }
  expect(screen.queryByText(sharedNotice)).toBeNull()
  expect(screen.getByRole('link', { name: 'Print label for Test PETG' })).toBeInTheDocument()
})


it('offers the same sealed match on the spool card and in its details', async () => {
  const request = await showInventory('operator', false, true, [42])
  expect(await screen.findByRole('button', { name: 'This is the sealed roll (#42)' })).toBeInTheDocument()
  fireEvent.click(screen.getByTitle('Edit spool'))
  const dialog = await screen.findByRole('dialog')
  expect(within(dialog).getByText(/Possible sealed match: spool #42/)).toBeInTheDocument()
  fireEvent.click(within(dialog).getByRole('button', { name: 'This is the sealed roll (#42)' }))
  await waitFor(() => expect(screen.queryByRole('dialog')).toBeNull())
  expect(request).toHaveBeenCalledWith('/api/spools/rfid-onboarding/1/merge', expect.objectContaining({
    method: 'POST', body: JSON.stringify({ sealed_spool_id: 42 }),
  }))
})

it('a viewer can choose a design from Print labels', async () => {
  await showInventory('viewer', false, false)
  fireEvent.click(screen.getByRole('checkbox', { name: 'Select Test PETG' }))
  expect(screen.queryByRole('button', { name: 'Archive' })).toBeNull()
  fireEvent.click(screen.getByRole('button', { name: 'Print labels' }))
  const dialog = within(await screen.findByRole('dialog', { name: 'Print Spool Labels' }))
  expect(await dialog.findByRole('option', { name: 'Medium (built-in)' })).toBeInTheDocument()
  expect(dialog.queryByRole('alert')).toBeNull()
  expect(screen.queryByRole('link', { name: 'Label designer' })).toBeNull()
})
