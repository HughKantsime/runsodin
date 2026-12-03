import { useEffect, useRef, useState } from 'react'
import { useQueryClient } from '@tanstack/react-query'
import { spools as spoolsApi, spoolTags as spoolTagsApi } from '../../api'
import type { SpoolTag, TagScanEntry } from '../../types/inventory'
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
  initialTags = [],
  editable,
  onTagsChanged,
}: SpoolTagsSectionProps) {
  const queryClient = useQueryClient()
  const [tags, setTags] = useState<SpoolTag[]>(initialTags)
  const [uid, setUid] = useState('')
  const [label, setLabel] = useState('')
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState('')
  const [readers, setReaders] = useState<TagScanEntry[]>([])
  const [selectedReader, setSelectedReader] = useState('')
  const [readersChecked, setReadersChecked] = useState(false)
  const [loadingReaders, setLoadingReaders] = useState(false)
  const [scanningPhone, setScanningPhone] = useState(false)
  const nfcAbortRef = useRef<AbortController | null>(null)
  const nfcAvailable = isWebNfcAvailable()

  useEffect(() => {
    setTags(initialTags)
  }, [spoolId, initialTags])

  useEffect(() => () => {
    nfcAbortRef.current?.abort()
  }, [])

  const refreshReaders = async () => {
    setLoadingReaders(true)
    setError('')
    try {
      const data = await spoolTagsApi.lastScan(undefined, orgId)
      const list = data?.readers && data.readers.length > 0 ? data.readers : (data ? [data] : [])
      setReaders(list)
      setSelectedReader(prev => (list.some(r => r.reader_id === prev) ? prev : (list[0]?.reader_id || '')))
      setReadersChecked(true)
    } catch (err: any) {
      setError(err?.message || 'Could not check recent reader scans.')
    } finally {
      setLoadingReaders(false)
    }
  }

  useEffect(() => {
    if (!editable) return
    let active = true
    spoolTagsApi.lastScan(undefined, orgId).then(data => {
      if (!active) return
      const list = data?.readers && data.readers.length > 0 ? data.readers : (data ? [data] : [])
      setReaders(list)
      setSelectedReader(list[0]?.reader_id || '')
      setReadersChecked(true)
    }).catch(() => {
      if (active) setReadersChecked(true)
    })
    return () => { active = false }
  }, [editable, orgId])

  const handleLink = async () => {
    const trimmed = uid.trim()
    if (!trimmed) {
      setError('Enter or scan a tag UID.')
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
      setError(err?.message || 'Could not link this tag.')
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
      setError(err?.message || 'Could not remove this tag.')
    } finally {
      setBusy(false)
    }
  }

  const handleUseLastScan = () => {
    const entry = readers.find(r => r.reader_id === selectedReader) || readers[0]
    if (!entry) return
    setUid(entry.uid)
    setError('')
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
      const scannedUid = await scanWebNfcUid(controller.signal)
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
    <section aria-label="Tags" className="mt-5 pt-4 border-t border-[var(--brand-card-border)] space-y-3">
      <div className="flex items-center justify-between gap-2">
        <h4 className="text-sm font-medium text-[var(--brand-text-primary)]">Tags</h4>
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
                  Remove
                </button>
              )}
            </li>
          ))}
        </ul>
      ) : (
        <p className="text-xs text-[var(--brand-text-muted)]">No tags linked to this spool yet.</p>
      )}

      {editable && tags.length < 10 && (
        <div className="space-y-2 pt-1">
          <div className="text-xs font-medium text-[var(--brand-text-secondary)]">Link a tag</div>
          <div className="grid grid-cols-1 sm:grid-cols-2 gap-2">
            <div>
              <label htmlFor={`spool-tag-uid-${spoolId}`} className="block text-xs text-[var(--brand-text-muted)] mb-1">
                Tag UID
              </label>
              <input
                id={`spool-tag-uid-${spoolId}`}
                type="text"
                value={uid}
                onChange={e => setUid(e.target.value)}
                placeholder="e.g. 04:A1:B2:C3:D4:E5:F6"
                className="w-full bg-[var(--brand-input-bg)] border border-[var(--brand-card-border)] rounded-md px-2.5 py-1.5 text-xs font-mono text-[var(--brand-text-primary)]"
              />
            </div>
            <div>
              <label htmlFor={`spool-tag-label-${spoolId}`} className="block text-xs text-[var(--brand-text-muted)] mb-1">
                Label (optional)
              </label>
              <input
                id={`spool-tag-label-${spoolId}`}
                type="text"
                maxLength={40}
                value={label}
                onChange={e => setLabel(e.target.value)}
                placeholder="e.g. Rim sticker"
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
              Link tag
            </button>
            {nfcAvailable && (
              <button
                type="button"
                disabled={busy}
                onClick={handlePhoneScan}
                className="px-3 py-1.5 rounded-md bg-[var(--brand-input-bg)] border border-[var(--brand-card-border)] hover:opacity-90 text-[var(--brand-text-secondary)] text-xs font-medium disabled:opacity-50"
              >
                {scanningPhone ? 'Cancel phone scan' : 'Scan with this phone'}
              </button>
            )}
          </div>
          {scanningPhone && (
            <p className="text-xs text-[var(--brand-text-muted)]">Hold the tag against the back of this phone.</p>
          )}

          <div className="pt-1 space-y-1.5">
            <div className="flex flex-wrap items-center justify-between gap-2">
              <label htmlFor={`spool-tag-reader-${spoolId}`} className="text-xs text-[var(--brand-text-muted)]">
                Use the last scan from reader
              </label>
              <button
                type="button"
                disabled={loadingReaders}
                onClick={refreshReaders}
                className="text-xs text-[var(--brand-primary)] underline disabled:opacity-50"
              >
                {loadingReaders ? 'Checking...' : 'Refresh readers'}
              </button>
            </div>
            {readers.length > 0 ? (
              <div className="flex flex-wrap gap-2">
                <select
                  id={`spool-tag-reader-${spoolId}`}
                  value={selectedReader}
                  onChange={e => setSelectedReader(e.target.value)}
                  className="flex-1 min-w-0 bg-[var(--brand-input-bg)] border border-[var(--brand-card-border)] rounded-md px-2.5 py-1.5 text-xs text-[var(--brand-text-primary)]"
                >
                  {readers.map(r => (
                    <option key={r.reader_id} value={r.reader_id}>
                      {r.reader_id} ({r.uid})
                    </option>
                  ))}
                </select>
                <button
                  type="button"
                  onClick={handleUseLastScan}
                  className="px-3 py-1.5 rounded-md bg-[var(--brand-input-bg)] border border-[var(--brand-card-border)] text-[var(--brand-text-secondary)] text-xs font-medium"
                >
                  Use last scan
                </button>
              </div>
            ) : (
              readersChecked && (
                <p className="text-xs text-[var(--brand-text-muted)]">
                  No reader scans in the last 60 seconds.
                </p>
              )
            )}
          </div>
        </div>
      )}
    </section>
  )
}
