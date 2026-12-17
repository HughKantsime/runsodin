import en from './en.json'
import de from './de.json'
import ja from './ja.json'
import es from './es.json'
import it from './it.json'

const translations = { en, de, ja, es, it }
export type Locale = keyof typeof translations
export const isSupportedLocale = (value: unknown): value is Locale =>
  typeof value === 'string' && Object.prototype.hasOwnProperty.call(translations, value)

type Values = Record<string, string | number>
export type Translate = (key: string, valuesOrFallback?: Values | string) => string

export function translator(locale: Locale): Translate {
  const rules = new Intl.PluralRules(locale)
  const catalog: Record<string, string> = translations[locale]
  const english: Record<string, string> = en
  return (key, options) => {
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
}

export const english = translator('en')
