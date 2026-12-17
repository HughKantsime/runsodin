import '../../test/preloadLocales'
import { MemoryRouter } from 'react-router-dom'
import { cleanup, fireEvent, render, screen, waitFor } from '@testing-library/react'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { afterEach, expect, it, vi } from 'vitest'
import { I18nProvider } from '../../contexts/I18nContext'
import { translator } from '../../i18n/translate'
import { auditSentence, SENTENCES } from '../../utils/auditSentence'
import AuditLogs from './AuditLogs'
import Permissions, { formatName } from './Permissions'
import RestoreSuperadmin from './RestoreSuperadmin'

vi.mock('../../permissions', () => ({ refreshPermissions: vi.fn() }))

afterEach(() => {
  cleanup()
  vi.unstubAllGlobals()
  localStorage.removeItem('odin-locale')
})

it('distinguishes rejecting a job from failing inspection in Japanese', () => {
  const t = translator('ja')
  expect(formatName('jobs.reject', t)).toBe('却下')
  expect(t('outcome.reject')).toBe('不合格')
})

it('leaves the area prefix to the matrix for unfamiliar actions', () => {
  expect(formatName('jobs.future_action', translator('en'))).toBe('Future action')
  expect(formatName('jobs.future_action', translator('de'))).toBe('future_action')
  expect(formatName('jobs.future_action.more', translator('ja'))).toBe('future_action.more')
})

for (const locale of ['de', 'ja'] as const) {
  const t = translator(locale)
  function show(child: React.ReactNode) {
    localStorage.setItem('odin-locale', locale)
    const writes: unknown[] = []
    const data = { page_access: { dashboard: ['admin'] }, action_access: { 'jobs.start': ['admin'] } }
    vi.stubGlobal('fetch', vi.fn(async (path: string, init?: RequestInit) => {
      if (init?.method === 'PUT') writes.push(JSON.parse(String(init.body)))
      return Response.json(path === '/api/settings/language' ? { language: locale } : data)
    }))
    const client = new QueryClient({ defaultOptions: { queries: { retry: false } } })
    render(<QueryClientProvider client={client}><MemoryRouter><I18nProvider>{child}</I18nProvider></MemoryRouter></QueryClientProvider>)
    return writes
  }

  it(`saves codes from the ${locale} matrix and can dismiss the irreversible reset`, async () => {
    const writes = show(<Permissions />)
    const label = t('permissions.role_permission_rolecode_item', {
      role: t('permissions.operator'), permission: t('permissions.start_job'), roleCode: 'operator', item: 'jobs.start',
    })
    fireEvent.click(await screen.findByRole('switch', { name: label }))
    fireEvent.click(screen.getByRole('button', { name: t('filamentForm.save') }))
    await waitFor(() => expect(writes).toEqual([{ page_access: { dashboard: ['admin'] }, action_access: { 'jobs.start': ['admin', 'operator'] } }]))
    fireEvent.click(screen.getByRole('button', { name: t('permissions.reset_defaults') }))
    expect(screen.getByText(t('permissions.reset_all_permissions_to_factory_defaults_this'))).toBeVisible()
    fireEvent.click(screen.getByRole('button', { name: t('common.cancel') }))
    expect(writes).toHaveLength(1)
  })

  it(`requires the exact username in the ${locale} account restoration warning`, () => {
    show(<RestoreSuperadmin user={{ id: 7, username: 'Ada' }} />)
    fireEvent.click(screen.getByRole('button'))
    expect(screen.getByText(t('restoreSuperadmin.this_revokes_education_grants_ends_school_membership'))).toBeVisible()
    const submit = screen.getByRole('button', { name: t('restoreSuperadmin.restore_account') })
    const input = screen.getByRole('textbox')
    fireEvent.change(input, { target: { value: 'ada' } })
    expect(submit).toBeDisabled()
    fireEvent.change(input, { target: { value: 'Ada' } })
    expect(submit).toBeEnabled()
  })

  it(`renders all audit sentences in ${locale} and keeps unknown events raw`, () => {
    for (const action of Object.keys(SENTENCES)) {
      const result = auditSentence(action, {}, 'Ada', { t })
      expect(result, action).toBeTruthy()
      expect(result, action).not.toBe(auditSentence(action, {}, 'Ada'))
    }
    expect(auditSentence('config.updated', { keys: ['key_name'] }, 'Ada', { t })).toContain('key_name')
    expect(auditSentence('future_event', {}, 'Ada', { t })).toBeNull()
  })

  it(`labels the model filter in ${locale} and preserves its audit code`, () => {
    show(<AuditLogs />)
    expect(screen.getByRole('option', { name: locale === 'ja' ? 'モデル' : 'Modell' })).toHaveValue('model')
  })
}
