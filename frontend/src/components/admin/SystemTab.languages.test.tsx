import '../../test/preloadLocales'
import { cleanup, fireEvent, render, screen, waitFor } from '@testing-library/react'
import { afterEach, expect, it, vi } from 'vitest'
import { I18nProvider } from '../../contexts/I18nContext'
import { renderNamed } from '../../i18n/renderNamed'
import { translator } from '../../i18n/translate'
import { adminLogs } from '../../api'
import LogViewer from './LogViewer'
import BackupRestore from './BackupRestore'

vi.mock('../../api', () => ({ fetchAPI: async () => ({ language: localStorage.getItem('odin-locale') }), adminLogs: { get: vi.fn() } }))

afterEach(() => {
  cleanup()
  vi.clearAllMocks()
  localStorage.removeItem('odin-locale')
})

it('places styled values by name when a translation reverses their order', () => {
  const { container } = render(<p>{renderNamed('{key} — {label}', {
    label: <strong>My {'{key}'}</strong>, key: <code>my_field</code>,
  })}</p>)
  expect(container).toHaveTextContent('my_field — My {key}')
  expect(screen.getByText('my_field').tagName).toBe('CODE')
  expect(screen.getByText('My {key}').tagName).toBe('STRONG')
})

for (const locale of ['de', 'ja'] as const) {
  const t = translator(locale)
  function show(child: React.ReactNode) {
    localStorage.setItem('odin-locale', locale)
    return render(<I18nProvider>{child}</I18nProvider>)
  }

  it(`displays ${locale} log levels while preserving the filter and log lines`, async () => {
    vi.mocked(adminLogs.get).mockResolvedValue({ source: 'backend', lines: ['[ERROR] Unchanged'] })
    show(<LogViewer />)
    expect(await screen.findByText('[ERROR] Unchanged')).toBeVisible()
    expect(screen.getByRole('button', { name: locale === 'de' ? 'Warnung (WARNING)' : '警告 (WARNING)' })).toBeVisible()
    fireEvent.click(screen.getByRole('button', { name: `${t('logViewer.error')} (ERROR)` }))
    await waitFor(() => expect(adminLogs.get).toHaveBeenCalledWith('backend', 500, 'ERROR', null))
  })

  it(`keeps the filename in the ${locale} database replacement warning`, () => {
    const view = show(<BackupRestore />)
    const file = new File([], 'MyBackup.db')
    fireEvent.change(view.container.querySelector('input[type=file]')!, { target: { files: [file] } })
    expect(screen.getByText(file.name).parentElement).toHaveTextContent(t('backupRestore.restore_from_file', { file: file.name }))
    expect(screen.getByText(t('backupRestore.the_next_restart_will_replace_the_database'))).toBeVisible()
    fireEvent.click(screen.getByRole('button', { name: t('common.cancel') }))
    expect(screen.queryByText(file.name)).toBeNull()
  })
}
