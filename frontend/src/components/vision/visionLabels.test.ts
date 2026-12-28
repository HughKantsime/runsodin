import { expect, it } from 'vitest'
import '../../test/preloadLocales'
import { english, translator } from '../../i18n/translate'
import { modelReadiness } from './visionLabels'

it('explains when a checked standby model will load', () => {
  expect(modelReadiness('standby', english)).toBe('standby; checked, loads when detection starts')
})

it.each(['en', 'de', 'es', 'it', 'ja'] as const)('names standby in the %s catalogue', async locale => {
  const catalogue = (await import(`../../i18n/${locale}.json`)).default
  const label = catalogue['vis.standby_loads_when_detection_starts']
  expect(label).toBeTruthy()
  expect(modelReadiness('standby', translator(locale))).toBe(label)
})
