/**
 * Browser Web NFC helper (Chromium on Android in a secure context).
 * Never instantiates NDEFReader or asks for permission until scanWebNfcUid is called.
 */

interface WebNfcReadingEvent extends Event {
  serialNumber?: string
  message?: { records: { recordType: string; mediaType?: string; data?: DataView }[] }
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
  return (await scanWebNfcTag(signal)).uid
}

export async function scanWebNfcTag(signal?: AbortSignal): Promise<{ uid: string; payload_b64?: string }> {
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

  return new Promise<{ uid: string; payload_b64?: string }>((resolve, reject) => {
    const cleanup = () => {
      if (signal) signal.removeEventListener('abort', onExternalAbort)
    }
    let settled = false
    const finish = (fn: () => void) => {
      if (settled) return
      settled = true
      fn()
      cleanup()
      localController.abort()
    }

    localController.signal.addEventListener('abort', () => {
      finish(() => reject(new Error('Tag scan cancelled.')))
    }, { once: true })

    reader.addEventListener('reading', (event) => {
      const uid = (event.serialNumber || '').trim()
      if (!uid) {
        finish(() => reject(new Error('This tag did not report a hardware UID.')))
        return
      }
      const record = event.message?.records.find(r => r.recordType === 'mime' && r.mediaType === 'application/vnd.openprinttag')
      const data = record?.data
      if (data && data.byteLength <= 8192) {
        const bytes = new Uint8Array(data.buffer, data.byteOffset, data.byteLength)
        finish(() => resolve({ uid, payload_b64: btoa(String.fromCharCode(...bytes)) }))
      } else {
        finish(() => resolve({ uid }))
      }
    }, { signal: localController.signal })

    reader.addEventListener('readingerror', () => {
      finish(() => reject(new Error('Could not read that tag. Hold it steady and try again.')))
    }, { signal: localController.signal })

    reader.scan({ signal: localController.signal }).catch((err: unknown) => {
      const message = err instanceof Error && err.message ? err.message : 'Could not start phone NFC scan.'
      finish(() => reject(new Error(message)))
    })
  })
}
