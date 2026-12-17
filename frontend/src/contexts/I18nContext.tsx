import { createContext, useContext, useMemo, useState, useEffect, useCallback, useRef, type ReactNode } from 'react'
import { fetchAPI } from '../api'

import { english, isSupportedLocale, loadLocale, localeLoaded, savedLocale, storedLocale, translator, type Locale, type Translate } from '../i18n/translate'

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

export function I18nProvider({ children, pendingLocale, localOnly = false, beforeSignIn = false }: {
  children: ReactNode
  pendingLocale?: Promise<Locale>
  localOnly?: boolean
  beforeSignIn?: boolean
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
    let serverApplied = false
    const controller = new AbortController()
    const current = () => active && revision === pickRevision.current && !controller.signal.aborted
    pendingLocale?.then(language => {
      if (active && !serverApplied && savedLocale() === language) setLocale(language)
    }).catch(() => {})

    // Public pages cannot use the signed-in client's 401 redirect or refusal notices.
    async function syncLanguage() {
      if (localOnly || (beforeSignIn && storedLocale())) return
      let language: unknown
      if (beforeSignIn) {
        const response = await fetch('/api/settings/language', { signal: controller.signal })
        if (!response.ok) return
        language = (await response.json()).language
        clearTimeout(timer)
        if (language === 'en') return
      } else {
        language = (await fetchAPI<{ language: unknown }>('/settings/language'))?.language
      }
      if (!current() || !isSupportedLocale(language) || language === storedLocale()) return
      if (!localeLoaded(language)) await loadLocale(language)
      if (!current() || (beforeSignIn && storedLocale())) return
      serverApplied = true
      setLocale(language)
      if (!beforeSignIn) localStorage.setItem('odin-locale', language)
    }
    const timer = beforeSignIn ? setTimeout(() => controller.abort(), 3000) : undefined
    syncLanguage().catch(() => {}).finally(() => clearTimeout(timer))
    return () => {
      active = false
      mounted.current = false
      clearTimeout(timer)
      controller.abort()
    }
  }, [pendingLocale, localOnly, beforeSignIn])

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
    if (beforeSignIn || localOnly) return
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
  }, [beforeSignIn, localOnly])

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
