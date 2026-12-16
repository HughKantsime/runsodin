import React, { StrictMode, useEffect } from 'react'
import { cleanup, render, screen, waitFor, act } from '@testing-library/react'
import { afterEach, beforeEach, expect, it, vi } from 'vitest'
import OIDCBootstrap, { oidcNavigation } from './OIDCBootstrap'

const request = vi.fn()
const mounted = vi.fn()
function Providers() { useEffect(mounted, []); return <div>Application</div> }
const response = (body: unknown = { username: 'teacher', role: 'operator', token_type: 'bearer', access_token: 'synthetic.'+btoa(JSON.stringify({sub:'teacher',role:'operator',exp:Date.now()/1000+60}))+'.signature' }, ok = true) =>
  ({ ok, redirected: false, json: async () => body })
beforeEach(() => {
  vi.stubGlobal('fetch', request)
  vi.spyOn(oidcNavigation, 'finish').mockImplementation(() => {})
  history.replaceState(null, '', '/')
})
afterEach(() => { cleanup(); vi.restoreAllMocks(); vi.unstubAllGlobals(); request.mockReset(); mounted.mockReset() })
function start(path: string) {
  history.replaceState(null, '', path)
  return render(<StrictMode><OIDCBootstrap><Providers /></OIDCBootstrap></StrictMode>)
}

it.each(['/', '/login'])('exchanges once before providers at %s, even with delayed StrictMode replay', async path => {
  let finish!: (value: unknown) => void
  request.mockReturnValueOnce(new Promise(resolve => { finish = resolve }))
    .mockResolvedValueOnce(response())
  start(`${path}#oidc_code=synthetic-code`)
  expect(screen.getByRole('status')).toBeInTheDocument()
  expect(location.search).toBe('')
  expect(location.hash).toBe('')
  expect(request).toHaveBeenCalledTimes(1)
  expect(mounted).not.toHaveBeenCalled()
  await act(async () => finish(response()))
  await waitFor(() => expect(oidcNavigation.finish).toHaveBeenCalledTimes(1))
  expect(request).toHaveBeenNthCalledWith(1, '/api/auth/oidc/exchange', expect.objectContaining({
    method: 'POST', body: JSON.stringify({ code: 'synthetic-code' }), credentials: 'include', cache: 'no-store', redirect: 'error',
  }))
  expect(request).toHaveBeenNthCalledWith(2, '/api/auth/me', expect.objectContaining({ credentials: 'include', cache: 'no-store', redirect: 'error' }))
  expect(mounted).not.toHaveBeenCalled()
})

it.each(['/#oidc_code=', '/?error=secret', '/login?error=', '/?error=x#oidc_code=a', '/#oidc_code=a&oidc_code=b'])('rejects malformed/provider callback %s', async path => {
  start(path)
  expect(await screen.findByRole('alert')).toHaveTextContent('SSO sign-in could not be completed')
  expect(screen.getByRole('link')).toHaveAttribute('href', '/login')
  expect(location.search).toBe('')
  expect(request).not.toHaveBeenCalled()
  expect(mounted).not.toHaveBeenCalled()
  expect(oidcNavigation.finish).not.toHaveBeenCalled()
})

it.each(['exchange', 'network', 'cookie', 'shape', 'json', 'redirect'])('fails closed on %s failure', async failure => {
  if (failure === 'network') request.mockRejectedValue(new Error('sensitive backend details'))
  else if (failure === 'exchange') request.mockResolvedValue(response({}, false))
  else request.mockResolvedValueOnce(response()).mockResolvedValueOnce(
    failure === 'cookie' ? response({}, false) : failure === 'redirect' ? { ...response(), redirected: true } :
      failure === 'json' ? { ...response(), json: async () => { throw new SyntaxError('Invalid JSON') } } : response({})
  )
  start('/#oidc_code=synthetic-code')
  expect(await screen.findByRole('alert')).not.toHaveTextContent('sensitive')
  expect(request).toHaveBeenCalledTimes(['exchange', 'network'].includes(failure) ? 1 : 2)
  expect(mounted).not.toHaveBeenCalled()
  expect(oidcNavigation.finish).not.toHaveBeenCalled()
})

it('waits for delayed session verification without mounting providers or exchanging again', async () => {
  let finish!: (value: unknown) => void
  request.mockResolvedValueOnce(response()).mockReturnValueOnce(new Promise(resolve => { finish = resolve }))
  start('/#oidc_code=synthetic-code')
  await waitFor(() => expect(request).toHaveBeenCalledTimes(2))
  expect(mounted).not.toHaveBeenCalled()
  expect(oidcNavigation.finish).not.toHaveBeenCalled()
  expect(screen.getByRole('status')).toBeInTheDocument()
  await act(async () => finish(response()))
  await waitFor(() => expect(oidcNavigation.finish).toHaveBeenCalledTimes(1))
  expect(request).toHaveBeenCalledTimes(2)
  expect(mounted).not.toHaveBeenCalled()
})

it.each(['/', '/login', '/printers', '/printers?error=filter'])('leaves normal route %s alone', path => {
  start(path)
  expect(screen.getByText('Application')).toBeInTheDocument()
  expect(request).not.toHaveBeenCalled()
  expect(location.pathname + location.search).toBe(path)
})

it.each(['mfa_required', 'mfa_setup_required'])('keeps providers and session checks blocked for %s', async flag => {
  request.mockResolvedValueOnce(response({ [flag]: true, access_token: 'synthetic-authority' }))
  if (flag === 'mfa_setup_required') request.mockResolvedValueOnce(response({
    secret: 'A'.repeat(32), qr_code: 'data:image/png;base64,synthetic', expires_at: Date.now()/1000+60,
  }))
  start('/#oidc_code=synthetic-code')
  await screen.findByRole('region', { name: 'Complete sign-in' })
  if (flag === 'mfa_setup_required') await screen.findByRole('img')
  expect(mounted).not.toHaveBeenCalled()
  expect(oidcNavigation.finish).not.toHaveBeenCalled()
  expect(request.mock.calls.some(([url]) => url === '/api/auth/me')).toBe(false)
  expect(location.search).toBe('')
})

it('ignores a code in the query string; only the fragment carries it', () => {
  start('/?oidc_code=synthetic-code')
  expect(screen.getByText('Application')).toBeInTheDocument()
  expect(request).not.toHaveBeenCalled()
})

it('exchanges a classroom receipt on its connection endpoint and verifies the session', async () => {
  request.mockResolvedValue(response())
  start('/#roster_code=one-time&roster_connection=12345678-1234-1234-1234-123456789abc')
  await waitFor(() => expect(oidcNavigation.finish).toHaveBeenCalledTimes(1))
  expect(request).toHaveBeenNthCalledWith(1, '/api/auth/classroom/12345678-1234-1234-1234-123456789abc/exchange',
    expect.objectContaining({ body: JSON.stringify({ code: 'one-time' }), credentials: 'include' }))
  expect(request).toHaveBeenNthCalledWith(2, '/api/auth/me', expect.anything())
})
it.each(['/#roster_code=x', '/#roster_code=x&roster_connection=../../admin',
  '/#roster_code=x&roster_connection=12345678-1234-1234-1234-123456789abc&oidc_code=ambiguous'])('refuses malformed classroom callback %s', async path => {
  start(path)
  expect(await screen.findByRole('alert')).toBeInTheDocument()
  expect(request).not.toHaveBeenCalled()
})
it('explains a Canvas launch awaiting its first reviewed roster import', async () => {
  start('/?error=roster_import_required')
  expect(await screen.findByRole('alert')).toHaveTextContent('Ask your school administrator to import it')
  expect(request).not.toHaveBeenCalled()
})


it('explains license refusal on the login page with a local login recovery link', async () => {
  start('/login?error=sso_license_required')
  expect(await screen.findByRole('alert')).toHaveTextContent('SSO needs an active license; use the local admin login.')
  expect(screen.getByRole('link')).toHaveAttribute('href', '/login')
  expect(location.pathname).toBe('/login')
  expect(location.search).toBe('')
  expect(request).not.toHaveBeenCalled()
  expect(oidcNavigation.finish).not.toHaveBeenCalled()
})

it.each([0, 'enrolled'] as const)('hands MFA feedback %s to the signed-in document', result => {
  vi.mocked(oidcNavigation.finish).mockRestore()
  const reload = vi.fn()
  vi.stubGlobal('location', {reload})
  history.replaceState(null, '', '/login')
  oidcNavigation.finish(result)
  expect(history.state).toEqual({mfaCompletion: result})
  expect(document.URL).toMatch(/\/$/)
  expect(reload).toHaveBeenCalledOnce()
})

it.each([
  ['oidc_group_not_allowed', 'None of your groups can sign in'],
  ['oidc_groups_unavailable', 'We could not check your groups'],
])('explains group sign-in refusal %s', async (reason, message) => {
  start('/?error=' + reason)
  expect(await screen.findByRole('alert')).toHaveTextContent(message)
  expect(request).not.toHaveBeenCalled()
})
