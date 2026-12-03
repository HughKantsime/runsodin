/**
 * Browser Web NFC helper (Chromium on Android in a secure context).
 * Never instantiates NDEFReader or asks for permission until scanWebNfcUid is called.
 */

interface WebNfcReadingEvent extends Event {
  serialNumber?: string
}

interface WebNfcReader {
  scan: (options?: { signal?: AbortSignal }) => Promise<void>
  addEventListener: (type: 'reading' | 'readingerror', listener: (event: WebNfcReadingEvent) => void, options?: { signal?: AbortSignal }) => void
}

type WebNfcReaderCtor = new () => WebNfcReader

function getNdefReaderCtor(): WebNfcReaderCtor | null {
  if (typeof window === 'undefined' || !window.isSecureContext) return null
  const ctor = (window as unknown as { NDEFReader?: WebNfcReaderCtor }).NDEFReader
  return typeof ctor === 'function' ? ctor : null
}

export function isWebNfcAvailable(): boolean {
  return getNdefReaderCtor() !== null
}

export async function scanWebNfcUid(signal?: AbortSignal): Promise<string> {
  const Ctor = getNdefReaderCtor()
  if (!Ctor) {
    throw new Error('Phone NFC scanning is not available in this browser.')
  }
  const reader = new Ctor()
  const localController = new AbortController()
  const onExternalAbort = () => localController.abort()
  if (signal) {
    if (signal.aborted) throw new Error('Tag scan cancelled.')
    signal.addEventListener('abort', onExternalAbort, { once: true })
  }

  return new Promise<string>((resolve, reject) => {
    const cleanup = () => {
      if (signal) signal.removeEventListener('abort', onExternalAbort)
    }
    const finish = (fn: () => void) => {
      cleanup()
      localController.abort()
      fn()
    }

    localController.signal.addEventListener('abort', () => {
      cleanup()
      reject(new Error('Tag scan cancelled.'))
    }, { once: true })

    reader.addEventListener('reading', (event) => {
      const uid = (event.serialNumber || '').trim()
      if (!uid) {
        finish(() => reject(new Error('This tag did not report a hardware UID.')))
        return
      }
      finish(() => resolve(uid))
    }, { signal: localController.signal })

    reader.addEventListener('readingerror', () => {
      finish(() => reject(new Error('Could not read that tag. Hold it steady and try again.')))
    }, { signal: localController.signal })

    reader.scan({ signal: localController.signal }).catch((err: unknown) => {
      cleanup()
      const message = err instanceof Error && err.message ? err.message : 'Could not start phone NFC scan.'
      reject(new Error(message))
    })
  })
}
