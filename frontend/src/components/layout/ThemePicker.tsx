import { useTranslation } from '../../contexts/I18nContext'
import { useEffect, useState } from 'react'
import { brandingColors, useBranding } from '../../BrandingContext'
import { useTheme } from '../../hooks/useTheme'
import type { ThemeFamily, ThemeMode } from '../../hooks/themePreferences'

export default function ThemePicker() {
  const { t } = useTranslation()
  const { theme, family, setFamily, setTheme, effectiveFamily, density, setDensity } = useTheme()
  const branding = useBranding()
  const [userAccent, setUserAccent] = useState(document.documentElement.dataset.userAccent)
  useEffect(() => {
    const observer = new MutationObserver(() => setUserAccent(document.documentElement.dataset.userAccent))
    observer.observe(document.documentElement, { attributes: true, attributeFilter: ['data-user-accent'] })
    return () => observer.disconnect()
  }, [])
  return <>
    <label className="block text-sm">{t('theme.family')}
      <select className="block w-full mt-1 p-2" value={family} onChange={e => setFamily(e.target.value as ThemeFamily)}>
        <option value="classic">Classic</option><option value="foundry">Foundry</option><option value="fjord">Fjord</option>
      </select>
    </label>
    <label className="block text-sm">{t('theme.appearance')}
      <select className="block w-full mt-1 p-2" value={theme} onChange={e => setTheme(e.target.value as ThemeMode)}>
        <option value="dark">{t('theme.dark')}</option><option value="light">{t('theme.light')}</option><option value="high-contrast">{t('theme.contrast')}</option>
      </select>
    </label>
    {family === 'foundry' && effectiveFamily === 'classic' && <p className="text-sm text-[var(--brand-text-secondary)]">{t('theme.fallback', { mode: theme === 'light' ? t('theme.light_mode') : t('theme.high_mode') })} {t('theme.return')}</p>}
    {family === 'fjord' && <>
      <div role="img" aria-label={t('theme.preview')} className="flex gap-2">
        {['light', 'dark'].map(mode => {
          const colors = brandingColors(branding, mode === 'light', true, userAccent)
          return <div key={mode} className="flex-1 min-w-0 p-2 [overflow-wrap:anywhere]" style={{ background: mode === 'light' ? '#f5f5f7' : '#0b0b0e', color: mode === 'light' ? '#1d1d1f' : '#f5f5f7', borderRadius: 16 }}>
          <span className="text-xs">{mode === 'light' ? t('theme.light') : t('theme.dark')}</span>
          <div className="mt-2 h-8 border" style={{ background: mode === 'light' ? '#ffffff' : '#18181c', borderColor: mode === 'light' ? '#e4e4e6' : '#2d2d30', borderRadius: 12 }} />
          <div aria-label={t('theme.fjord_primary', { mode: mode === 'light' ? t('theme.light_mode') : t('theme.dark_mode') })} className="mt-2 px-2 py-1 text-xs rounded-full" style={{ background: colors['--brand-primary'] || (mode === 'light' ? '#9a5b00' : '#ffb340'), color: colors['--brand-on-primary'] || (mode === 'light' ? '#ffffff' : '#1d1d1f') }}>{t('theme.primary')}</div>
          <div role="img" aria-label={t('theme.fjord_accent', { mode: mode === 'light' ? t('theme.light_mode') : t('theme.dark_mode') })} className="mt-2 h-2 w-8 rounded-full" style={{ background: colors['--brand-accent'] || (mode === 'light' ? '#f5a524' : '#ffb340') }} />
        </div>})}
      </div>
      <label className="block text-sm">{t('theme.density')}
        <select className="block w-full mt-1 p-2" value={density} onChange={e => setDensity(e.target.value as 'comfortable' | 'compact')}>
          <option value="comfortable">{t('theme.comfortable')}</option><option value="compact">{t('theme.compact')}</option>
        </select>
      </label>
      {effectiveFamily === 'classic' && <p role="status" className="text-sm text-[var(--brand-text-secondary)]">{t('theme.fjord')}</p>}
    </>}
  </>
}
