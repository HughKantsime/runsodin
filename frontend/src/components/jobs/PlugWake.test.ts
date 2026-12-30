import '../../test/preloadLocales'
import { expect, it } from 'vitest'
import { dispatchFailure } from '../../api/jobDispatch'
import { translator } from '../../i18n/translate'
import { waitingLine } from './waitingLine'

const waking = 'The plug was switched on and the printer is starting up; no print command was sent'

it('explains how to resend after a wake and what to check after a failed wake', () => {
  expect(dispatchFailure(waking, translator('en'))).toBe('The plug was switched on and the printer is starting up. Send the job again when the printer is online.')
  expect(waitingLine({ code: 'plug_wake_failed' })).toBe('The printer did not start after its plug was switched on. Check the plug and the printer.')
})

it.each(['en', 'de', 'es', 'it', 'ja'] as const)('uses the %s catalogue and preserves extra warnings', async locale => {
  const t = translator(locale)
  const { default: catalogue } = await import(`../../i18n/${locale}.json`)
  expect(dispatchFailure(waking, t)).toBe(catalogue['dispatch.printer_waking'])
  expect(waitingLine({ code: 'plug_wake_failed' }, t)).toBe(catalogue['waiting.plug_wake_failed'])
  const warning = waking + '; Dispatch claim requires explicit reconciliation'
  expect(dispatchFailure(warning, t)).toBe(warning)
})
