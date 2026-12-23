import { useCallback, useLayoutEffect, useRef, useState } from 'react'
import { timelapses } from '../api'
import { useTranslation } from '../contexts/I18nContext'
import { RequestFallback } from '../i18n/requestError'

export function useMediaRetry(id: number | null, etag?: string) {
  const { t } = useTranslation()
  const [generation, setGeneration] = useState(0)
  const [attempt, setAttempt] = useState(0)
  const [failure, setFailure] = useState<{ cause?: RequestFallback } | null>(null)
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
  function retry() {
    reset()
    setGeneration(value => value + 1)
  }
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
      if (check.signal.aborted) return
      const waiting = err instanceof RequestFallback && err.code && ['slow', 'offline', 'changed', 'busy'].includes(err.code)
      setFailure(waiting ? { cause: err } : {})
    }
  }

  return { attempt, reloadKey: `${generation}:${attempt}`, error: failure?.cause?.translate(t), failed: !!failure, onError, reset, retry }
}
