import { useCallback, useLayoutEffect, useRef, useState } from 'react'
import { timelapses } from '../api'
import { useTranslation } from '../contexts/I18nContext'
import { requestMessage } from '../i18n/requestError'

export function useMediaRetry(id: number | null, etag?: string) {
  const { t } = useTranslation()
  const [attempt, setAttempt] = useState(0)
  const [failure, setFailure] = useState<{ cause?: Error } | null>(null)
  const controller = useRef<AbortController | null>(null)

  const cancel = useCallback(() => {
    controller.current?.abort()
    controller.current = null
  }, [])
  const reset = useCallback(() => {
    cancel()
    setAttempt(0)
    setFailure(null)
  }, [cancel])
  useLayoutEffect(reset, [id, etag, reset])
  // Keep the check claimed until this video is replaced, even after a failure.
  useLayoutEffect(() => cancel, [id, etag, attempt, cancel])

  async function onError() {
    if (id == null || controller.current) return
    const check = new AbortController()
    controller.current = check
    try {
      await timelapses.checkMedia(id, check.signal, etag, 'stream')
      if (check.signal.aborted) return
      if (attempt === 0) setAttempt(1)
      else setFailure({})
    } catch (err) {
      if (check.signal.aborted || (err instanceof Error && err.name === 'AbortError')) return
      setFailure({ cause: err instanceof Error ? err : undefined })
    }
  }

  return { attempt, error: requestMessage(failure?.cause, t), failed: !!failure, onError, reset }
}
