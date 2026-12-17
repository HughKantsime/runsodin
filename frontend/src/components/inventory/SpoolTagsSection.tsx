import { requestMessage } from '../../i18n/requestError'
import { useTranslation } from '../../contexts/I18nContext'
import { useEffect, useRef, useState } from 'react'
import { useQueryClient } from '@tanstack/react-query'
import { spools as spoolsApi } from '../../api'
import type { SpoolTag } from '../../types/inventory'
import LastScanPicker from './LastScanPicker'
import { isWebNfcAvailable, scanWebNfcUid } from './webNfc'

interface SpoolTagsSectionProps {
  spoolId: number
  orgId?: number | null
  initialTags?: SpoolTag[]
  editable: boolean
  onTagsChanged?: (tags: SpoolTag[]) => void
}

export default function SpoolTagsSection({
  spoolId,
  orgId = null,
  initialTags,
  editable,
  onTagsChanged,
}: SpoolTagsSectionProps) {
  const { t } = useTranslation()
  const queryClient = useQueryClient()
  const [tags, setTags] = useState<SpoolTag[]>(() => initialTags ?? [])
  const [uid, setUid] = useState('')
  const [label, setLabel] = useState('')
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState('')
  const [scanningPhone, setScanningPhone] = useState(false)
  const nfcAbortRef = useRef<AbortController | null>(null)
  const cancelReaderRefresh = useRef<(() => void) | null>(null)
  const nfcAvailable = isWebNfcAvailable()

  useEffect(() => () => {
    nfcAbortRef.current?.abort()
  }, [])

  const handleLink = async () => {
    cancelReaderRefresh.current?.()
    const trimmed = uid.trim()
    if (!trimmed) {
      setError(t('spoolTag.enter'))
      return
    }
    setBusy(true)
    setError('')
    try {
      const created = await spoolsApi.linkTag(spoolId, {
        uid: trimmed,
        label: label.trim() || null,
      })
      const next = [...tags, created]
      setTags(next)
      setUid('')
      setLabel('')
      onTagsChanged?.(next)
      queryClient.invalidateQueries({ queryKey: ['spools'] })
    } catch (err: any) {
      setError(requestMessage(err, t) || t('spoolTag.link_failed'))
    } finally {
      setBusy(false)
    }
  }

  const handleRemove = async (tagUid: string) => {
    setBusy(true)
    setError('')
    try {
      await spoolsApi.unlinkTag(spoolId, tagUid)
      const next = tags.filter(t => t.uid !== tagUid)
      setTags(next)
      onTagsChanged?.(next)
      queryClient.invalidateQueries({ queryKey: ['spools'] })
    } catch (err: any) {
      setError(requestMessage(err, t) || t('spoolTag.remove_failed'))
    } finally {
      setBusy(false)
    }
  }

  const handlePhoneScan = async () => {
    if (scanningPhone) {
      nfcAbortRef.current?.abort()
      setScanningPhone(false)
      return
    }
    const controller = new AbortController()
    nfcAbortRef.current = controller
    setScanningPhone(true)
    setError('')
    try {
      const scannedUid = await scanWebNfcUid(controller.signal, t)
      setUid(scannedUid)
    } catch (err: any) {
      if (err?.message && err.message !== 'Tag scan cancelled.') {
        setError(err.message)
      }
    } finally {
      setScanningPhone(false)
      nfcAbortRef.current = null
    }
  }

  return (
    <section aria-label={t('spools.tags')} className="mt-5 pt-4 border-t border-[var(--brand-card-border)] space-y-3">
      <div className="flex items-center justify-between gap-2">
        <h4 className="text-sm font-medium text-[var(--brand-text-primary)]">{t('spools.tags')}</h4>
        <span className="text-xs text-[var(--brand-text-muted)]">{tags.length} / 10</span>
      </div>

      {error && (
        <p role="alert" className="text-red-400 text-xs">{error}</p>
      )}

      {tags.length > 0 ? (
        <ul className="space-y-1.5">
          {tags.map(tag => (
            <li
              key={tag.uid}
              className="flex flex-wrap items-center justify-between gap-2 px-2.5 py-1.5 rounded-md bg-[var(--brand-input-bg)] border border-[var(--brand-card-border)] text-xs"
            >
              <div className="min-w-0">
                <span className="font-mono text-[var(--brand-text-primary)] break-all">{tag.uid}</span>
                {tag.label && (
                  <span className="ml-2 text-[var(--brand-text-muted)] break-words">{tag.label}</span>
                )}
              </div>
              {editable && (
                <button
                  type="button"
                  disabled={busy}
                  onClick={() => handleRemove(tag.uid)}
                  className="px-2 py-1 rounded text-xs text-red-400 hover:bg-red-900/30 disabled:opacity-50"
                >
                  {t('common.remove')}
                </button>
              )}
            </li>
          ))}
        </ul>
      ) : (
        <p className="text-xs text-[var(--brand-text-muted)]">{t('spoolTag.none')}</p>
      )}

      {editable && tags.length < 10 && (
        <div className="space-y-2 pt-1">
          <div className="text-xs font-medium text-[var(--brand-text-secondary)]">{t('spoolTag.link_title')}</div>
          <div className="grid grid-cols-1 sm:grid-cols-2 gap-2">
            <div>
              <label htmlFor={`spool-tag-uid-${spoolId}`} className="block text-xs text-[var(--brand-text-muted)] mb-1">
                {t('spoolTag.uid')}
              </label>
              <input
                id={`spool-tag-uid-${spoolId}`}
                type="text"
                value={uid}
                onChange={e => setUid(e.target.value)}
                placeholder={t('spoolTag.example')}
                className="w-full bg-[var(--brand-input-bg)] border border-[var(--brand-card-border)] rounded-md px-2.5 py-1.5 text-xs font-mono text-[var(--brand-text-primary)]"
              />
            </div>
            <div>
              <label htmlFor={`spool-tag-label-${spoolId}`} className="block text-xs text-[var(--brand-text-muted)] mb-1">
                {t('spoolTag.label')}
              </label>
              <input
                id={`spool-tag-label-${spoolId}`}
                type="text"
                maxLength={40}
                value={label}
                onChange={e => setLabel(e.target.value)}
                placeholder={t('spoolTag.sticker')}
                className="w-full bg-[var(--brand-input-bg)] border border-[var(--brand-card-border)] rounded-md px-2.5 py-1.5 text-xs text-[var(--brand-text-primary)]"
              />
            </div>
          </div>

          <div className="flex flex-wrap items-center gap-2">
            <button
              type="button"
              disabled={busy || !uid.trim()}
              onClick={handleLink}
              className="px-3 py-1.5 rounded-md bg-[var(--brand-primary)] hover:opacity-90 text-white text-xs font-medium disabled:opacity-50"
            >
              {t('spoolTag.link')}
            </button>
            {nfcAvailable && (
              <button
                type="button"
                disabled={busy}
                onClick={handlePhoneScan}
                className="px-3 py-1.5 rounded-md bg-[var(--brand-input-bg)] border border-[var(--brand-card-border)] hover:opacity-90 text-[var(--brand-text-secondary)] text-xs font-medium disabled:opacity-50"
              >
                {scanningPhone ? t('spoolTag.cancel') : t('spoolTag.scan')}
              </button>
            )}
          </div>
          {scanningPhone && (
            <p className="text-xs text-[var(--brand-text-muted)]">{t('spoolTag.hold')}</p>
          )}

          <LastScanPicker key={orgId} orgId={orgId} disabled={busy} cancelRefreshRef={cancelReaderRefresh}
            onUse={scanned => { setUid(scanned); setError('') }} />
        </div>
      )}
    </section>
  )
}
