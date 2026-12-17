import { createContext, useContext, useMemo, useState, useEffect, useCallback, useRef, type ReactNode } from 'react'
import { fetchAPI } from '../api'

import { english, isSupportedLocale, translator, type Locale, type Translate } from '../i18n/translate'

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

export function I18nProvider({ children }: { children: ReactNode }) {
  const [locale, setLocale] = useState<Locale>(() => {
    const saved = localStorage.getItem('odin-locale')
    return isSupportedLocale(saved) ? saved : 'en'
  })

  const choiceRevision = useRef(0)
  const mounted = useRef(false)
  // Load from server config on mount
  useEffect(() => {
    mounted.current = true
    let active = true
    const revision = choiceRevision.current
    fetchAPI<{ language: unknown }>('/settings/language').then(data => {
      if (active && revision === choiceRevision.current && data && isSupportedLocale(data.language)) {
        setLocale(data.language)
        localStorage.setItem('odin-locale', data.language)
      }
    }).catch(() => {})
    return () => { active = false; mounted.current = false }
  }, [])

  const changeLocale = useCallback(async (newLocale: string) => {
    if (!isSupportedLocale(newLocale)) return
    const revision = ++choiceRevision.current
    const previous = localStorage.getItem('odin-locale') || 'en'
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
        const restored = isSupportedLocale(previous) ? previous : 'en'
        setLocale(restored)
        localStorage.setItem('odin-locale', restored)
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
