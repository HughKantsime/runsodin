import { createContext, useContext, useMemo, useState, useEffect, useCallback, useRef, type ReactNode } from 'react'
import { fetchAPI } from '../api'

import { english, isSupportedLocale, loadLocale, localeLoaded, savedLocale, translator, type Locale, type Translate } from '../i18n/translate'

const LANGUAGES = [
  { code: 'en', name: 'English', flag: '🇺🇸' },
  { code: 'de', name: 'Deutsch', flag: '🇩🇪' },
  { code: 'it', name: 'Italiano', flag: '🇮🇹' },
  { code: 'ja', name: '日本語', flag: '🇯🇵' },
  { code: 'es', name: 'Español', flag: '🇪🇸' },
]

interface I18nValue {
  locale: Locale;
  setLocale: (locale: string) => Promise<void>;
  t: Translate;
  formatLocale?: string;
  LANGUAGES: typeof LANGUAGES;
}
const I18nContext = createContext<I18nValue | null>(null)

export function I18nProvider({ children, pendingLocale, localOnly = false }: {
  children: ReactNode
  pendingLocale?: Promise<Locale>
  localOnly?: boolean
}) {
  const [locale, setLocale] = useState<Locale>(() => {
    const saved = savedLocale()
    return localeLoaded(saved) ? saved : 'en'
  })

  const pickRevision = useRef(0)
  const choiceRevision = useRef(0)
  const mounted = useRef(false)
  // Load from server config on mount
  useEffect(() => {
    mounted.current = true
    let active = true
    const revision = pickRevision.current
    // A server update or a successful pick may have replaced the timed-out preference.
    pendingLocale?.then(language => {
      if (active && savedLocale() === language) setLocale(language)
    }).catch(() => {})
    if (!localOnly) fetchAPI<{ language: unknown }>('/settings/language').then(async data => {
      const language = data?.language
      if (!active || revision !== pickRevision.current || !isSupportedLocale(language)) return
      // A matching preference may still be loading, or have failed at startup.
      if (language === localStorage.getItem('odin-locale')) return
      if (!localeLoaded(language)) await loadLocale(language)
      if (!active || revision !== pickRevision.current) return
      setLocale(language)
      localStorage.setItem('odin-locale', language)
    }).catch(() => {})
    return () => { active = false; mounted.current = false }
  }, [pendingLocale, localOnly])

  const changeLocale = useCallback(async (newLocale: string) => {
    if (!mounted.current || !isSupportedLocale(newLocale)) return
    const pick = ++pickRevision.current
    if (!localeLoaded(newLocale)) {
      try { await loadLocale(newLocale) } catch (e) {
        if (pick === pickRevision.current) throw e
      }
    }
    if (!mounted.current || pick !== pickRevision.current) return
    // Only an applied pick supersedes rollback of an earlier save.
    const revision = ++choiceRevision.current
    const previous = savedLocale()
    setLocale(newLocale)
    localStorage.setItem('odin-locale', newLocale)
    // Save to server
    try {
      await fetchAPI('/settings/language', {
        method: 'PUT',
        body: JSON.stringify({ language: newLocale })
      })
    } catch (e) {
      if (mounted.current && choiceRevision.current === revision) {
        setLocale(localeLoaded(previous) ? previous : 'en')
        localStorage.setItem('odin-locale', previous)
      }
      throw e
    }
  }, [])

  const t = useMemo(() => translator(locale), [locale])

  return (
    <I18nContext.Provider value={{ locale, formatLocale: locale === 'en' ? undefined : locale, setLocale: changeLocale, t, LANGUAGES }}>
      {children}
    </I18nContext.Provider>
  )
}

export function useTranslation(): I18nValue {
  const ctx = useContext(I18nContext)
  if (!ctx) {
    // Fallback for components outside provider
    return {
      t: english,
      locale: 'en',
      setLocale: async () => {},
      LANGUAGES
    }
  }
  return ctx
}

export { LANGUAGES }
export default I18nContext
