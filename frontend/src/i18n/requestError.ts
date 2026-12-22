import { english, type Translate } from './translate'

// Keep Error.message stable for callers outside localized screens. Only client
// fallbacks carry a translation, even when a server sends the same words.
export class RequestFallback extends Error {
  constructor(readonly translate: (t: Translate) => string, readonly code?: string) {
    super(translate(english))
  }
}

export function requestMessage(error: Error | null | undefined, t: Translate) {
  return error instanceof RequestFallback ? error.translate(t) : error?.message
}
