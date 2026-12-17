import { loadLocale } from '../i18n/translate'

// These suites call translator synchronously or mount a provider without main.tsx.
await Promise.all((['de', 'es', 'it', 'ja'] as const).map(loadLocale))
