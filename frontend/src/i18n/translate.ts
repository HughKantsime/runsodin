import en from './en.json'

const loaders = {
  de: () => import('./de.json'),
  ja: () => import('./ja.json'),
  es: () => import('./es.json'),
  it: () => import('./it.json'),
}
export type Locale = 'en' | keyof typeof loaders
export const isSupportedLocale = (value: unknown): value is Locale =>
  value === 'en' || (typeof value === 'string' && Object.prototype.hasOwnProperty.call(loaders, value))

const translations: Partial<Record<Locale, Record<string, string>>> = { en }
const pending: Partial<Record<Locale, Promise<void>>> = {}

export function localeLoaded(locale: Locale) {
  return !!translations[locale]
}

export function loadLocale(locale: Locale): Promise<void> {
  if (locale === 'en' || localeLoaded(locale)) return Promise.resolve()
  return pending[locale] ??= loaders[locale]()
    .then(module => { translations[locale] = module.default })
    .finally(() => { delete pending[locale] })
}

export function storedLocale(): Locale | undefined {
  try {
    const saved = localStorage.getItem('odin-locale')
    if (saved !== null) return isSupportedLocale(saved) ? saved : 'en'
  } catch { /* Storage can be blocked before sign-in. */ }
  return undefined
}

export function savedLocale(): Locale {
  const saved = storedLocale()
  if (saved) return saved
  const browser = typeof navigator !== 'undefined' && navigator.language?.split('-')[0].toLowerCase()
  return isSupportedLocale(browser) ? browser : 'en'
}

type Values = Record<string, string | number>
export interface Translate {
  (key: string, valuesOrFallback?: Values | string): string
  readonly locale: Locale
}

export function translator(locale: Locale): Translate {
  const rules = new Intl.PluralRules(locale)
  const catalog: Record<string, string> = translations[locale]
  const english: Record<string, string> = en
  const translate = (key: string, options?: Values | string) => {
    const values = typeof options === 'object' ? options : undefined
    const suffix = typeof values?.count === 'number' ? rules.select(values.count) : undefined
    const lookup = (messages: Record<string, string>) => {
      const get = (name: string) => Object.prototype.hasOwnProperty.call(messages, name) ? messages[name] : undefined
      return (suffix && (get(`${key}_${suffix}`) || get(`${key}_other`))) || get(key)
    }
    const message = lookup(catalog) || lookup(english) || (typeof options === 'string' && options) || key
    return values ? message.replace(/\{(\w+)\}/g, (token, name) =>
      Object.prototype.hasOwnProperty.call(values, name) ? String(values[name]) : token) : message
  }
  return Object.assign(translate, { locale })
}

export const english = translator('en')
