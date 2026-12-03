import { useEffect, useRef, useState } from 'react'
import { useQueryClient } from '@tanstack/react-query'
import { spools as spoolsApi, spoolTags as spoolTagsApi } from '../../api'
import { canDo } from '../../permissions'
import { materialLabel } from '../../utils/shared'
import type { Spool, SpoolLookup, TagScanEntry } from '../../types/inventory'
import { Modal } from '../ui'
import { isWebNfcAvailable, scanWebNfcUid } from './webNfc'

interface FindByTagModalProps {
  isOpen: boolean
  onClose: () => void
  spoolsList: Spool[]
  orgId?: number | null
  onOpenSpool?: (spool: Spool) => void
}

export default function FindByTagModal({
  isOpen,
  onClose,
  spoolsList,
  orgId = null,
  onOpenSpool,
}: FindByTagModalProps) {
  const queryClient = useQueryClient()
  const canEdit = canDo('spools.edit')
  const nfcAvailable = isWebNfcAvailable()

  const [uid, setUid] = useState('')
  const [found, setFound] = useState<SpoolLookup | null>(null)
  const [unknownUid, setUnknownUid] = useState<string | null>(null)
  const [error, setError] = useState('')
  const [busy, setBusy] = useState(false)

  const [readers, setReaders] = useState<TagScanEntry[]>([])
  const [selectedReader, setSelectedReader] = useState('')
  const [readersChecked, setReadersChecked] = useState(false)
  const [loadingReaders, setLoadingReaders] = useState(false)

  const [showLinkPicker, setShowLinkPicker] = useState(false)
  const [linkSpoolId, setLinkSpoolId] = useState('')
  const [linkLabel, setLinkLabel] = useState('')
  const [linkedNotice, setLinkedNotice] = useState('')

  const [scanningPhone, setScanningPhone] = useState(false)
  const nfcAbortRef = useRef<AbortController | null>(null)

  const editableSpools = spoolsList.filter(s => s.org_write_allowed !== false && s.status !== 'archived')

  useEffect(() => () => {
    nfcAbortRef.current?.abort()
  }, [])

  const loadReaders = async () => {
    if (!canEdit) return
    setLoadingReaders(true)
    try {
      const data = await spoolTagsApi.lastScan(undefined, orgId)
      const list = data?.readers && data.readers.length > 0 ? data.readers : (data ? [data] : [])
      setReaders(list)
      setSelectedReader(prev => (list.some(r => r.reader_id === prev) ? prev : (list[0]?.reader_id || '')))
    } catch {
      setReaders([])
    } finally {
      setReadersChecked(true)
      setLoadingReaders(false)
    }
  }

  useEffect(() => {
    if (!isOpen) return
    setError('')
    setLinkedNotice('')
    if (canEdit) {
      loadReaders()
    }
  }, [isOpen, canEdit, orgId])

  const lookupUid = async (rawUid: string) => {
    const trimmed = rawUid.trim()
    if (!trimmed) {
      setError('Enter or scan a tag UID.')
      return
    }
    setBusy(true)
    setError('')
    setFound(null)
    setUnknownUid(null)
    setShowLinkPicker(false)
    setLinkedNotice('')
    try {
      const result = await spoolsApi.lookupByTag(trimmed)
      setFound(result)
      const matched = spoolsList.find(s => s.id === result.id)
      if (matched && onOpenSpool && canEdit && matched.org_write_allowed !== false) {
        onOpenSpool(matched)
      }
    } catch (err: any) {
      const status = err?.status
      if (status === 404 || /not found/i.test(String(err?.message || ''))) {
        setUnknownUid(trimmed)
        if (editableSpools.length > 0) {
          setLinkSpoolId(String(editableSpools[0].id))
        }
      } else {
        setError(err?.message || 'Could not look up that tag.')
      }
    } finally {
      setBusy(false)
    }
  }

  const handleReaderLookup = () => {
    const entry = readers.find(r => r.reader_id === selectedReader) || readers[0]
    if (!entry) return
    setUid(entry.uid)
    lookupUid(entry.uid)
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
      await lookupUid(scannedUid)
    } catch (err: any) {
      if (err?.message && err.message !== 'Tag scan cancelled.') {
        setError(err.message)
      }
    } finally {
      setScanningPhone(false)
      nfcAbortRef.current = null
    }
  }

  const handleLinkToSpool = async () => {
    if (!unknownUid || !linkSpoolId) return
    setBusy(true)
    setError('')
    try {
      const targetId = Number(linkSpoolId)
      await spoolsApi.linkTag(targetId, {
        uid: unknownUid,
        label: linkLabel.trim() || null,
      })
      queryClient.invalidateQueries({ queryKey: ['spools'] })
      setLinkedNotice(`Linked tag ${unknownUid.toUpperCase()} to spool #${targetId}.`)
      setUnknownUid(null)
      setShowLinkPicker(false)
      setLinkLabel('')
      const refreshed = await spoolsApi.lookupByTag(unknownUid)
      setFound(refreshed)
    } catch (err: any) {
      setError(err?.message || 'Could not link this tag to the selected spool.')
    } finally {
      setBusy(false)
    }
  }

  const matchedInList = found ? spoolsList.find(s => s.id === found.id) : null

  return (
    <Modal isOpen={isOpen} onClose={onClose} title="Find by tag" size="md">
      <div className="space-y-4">
        <div className="space-y-2">
          <label htmlFor="find-by-tag-uid" className="block text-sm text-[var(--brand-text-secondary)]">
            Tag UID
          </label>
          <div className="flex flex-wrap gap-2">
            <input
              id="find-by-tag-uid"
              type="text"
              value={uid}
              onChange={e => setUid(e.target.value)}
              onKeyDown={e => { if (e.key === 'Enter') { e.preventDefault(); lookupUid(uid) } }}
              placeholder="e.g. 04:A1:B2:C3:D4:E5:F6"
              className="flex-1 min-w-0 bg-[var(--brand-input-bg)] border border-[var(--brand-card-border)] rounded-md px-3 py-2 text-sm font-mono text-[var(--brand-text-primary)]"
            />
            <button
              type="button"
              disabled={busy || !uid.trim()}
              onClick={() => lookupUid(uid)}
              className="px-4 py-2 rounded-md bg-[var(--brand-primary)] hover:opacity-90 text-white text-sm font-medium disabled:opacity-50"
            >
              Find spool
            </button>
          </div>
          {nfcAvailable && (
            <div className="pt-1">
              <button
                type="button"
                disabled={busy}
                onClick={handlePhoneScan}
                className="px-3 py-2 rounded-md bg-[var(--brand-input-bg)] border border-[var(--brand-card-border)] text-[var(--brand-text-secondary)] text-sm font-medium disabled:opacity-50"
              >
                {scanningPhone ? 'Cancel phone scan' : 'Scan with this phone'}
              </button>
              {scanningPhone && (
                <p className="text-xs text-[var(--brand-text-muted)] mt-1">
                  Hold the tag against the back of this phone.
                </p>
              )}
            </div>
          )}
        </div>

        {canEdit && (
          <div className="p-3 rounded-md bg-[var(--brand-input-bg)] border border-[var(--brand-card-border)] space-y-2">
            <div className="flex flex-wrap items-center justify-between gap-2">
              <label htmlFor="find-by-tag-reader" className="text-xs font-medium text-[var(--brand-text-secondary)]">
                Use the last scan from reader
              </label>
              <button
                type="button"
                disabled={loadingReaders}
                onClick={loadReaders}
                className="text-xs text-[var(--brand-primary)] underline disabled:opacity-50"
              >
                {loadingReaders ? 'Checking...' : 'Refresh readers'}
              </button>
            </div>
            {readers.length > 0 ? (
              <div className="flex flex-wrap gap-2">
                <select
                  id="find-by-tag-reader"
                  value={selectedReader}
                  onChange={e => setSelectedReader(e.target.value)}
                  className="flex-1 min-w-0 bg-[var(--brand-card-bg)] border border-[var(--brand-card-border)] rounded-md px-2.5 py-1.5 text-xs text-[var(--brand-text-primary)]"
                >
                  {readers.map(r => (
                    <option key={r.reader_id} value={r.reader_id}>
                      {r.reader_id} ({r.uid})
                    </option>
                  ))}
                </select>
                <button
                  type="button"
                  disabled={busy}
                  onClick={handleReaderLookup}
                  className="px-3 py-1.5 rounded-md bg-[var(--brand-primary)] hover:opacity-90 text-white text-xs font-medium disabled:opacity-50"
                >
                  Look up last scan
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
        )}

        {error && (
          <p role="alert" className="text-sm text-red-400">{error}</p>
        )}

        {linkedNotice && (
          <p className="text-sm text-green-400">{linkedNotice}</p>
        )}

        {found && (
          <div className="p-3 rounded-md bg-[var(--brand-input-bg)] border border-[var(--brand-card-border)] space-y-2">
            <div className="flex items-center gap-3">
              {found.color_hex && (
                <div
                  className="w-8 h-8 rounded-full border border-[var(--brand-card-border)] shrink-0"
                  style={{ backgroundColor: `#${found.color_hex.replace(/^#/, '')}` }}
                />
              )}
              <div className="min-w-0">
                <div className="font-medium text-sm text-[var(--brand-text-primary)] break-words">
                  {[found.brand, found.name].filter(Boolean).join(' ') || `Spool #${found.id}`}
                </div>
                <div className="text-xs text-[var(--brand-text-muted)]">
                  {found.material ? materialLabel(found.material) : 'Unknown material'}
                  {found.remaining_weight != null ? ` · ${found.remaining_weight.toFixed(0)}g remaining` : ''}
                </div>
                {found.qr_code && (
                  <div className="text-xs font-mono text-[var(--brand-text-muted)]">{found.qr_code}</div>
                )}
              </div>
            </div>
            {found.tags && found.tags.length > 0 && (
              <ul className="flex flex-wrap gap-1.5 pt-1">
                {found.tags.map(t => (
                  <li
                    key={t.uid}
                    className="px-2 py-0.5 rounded bg-[var(--brand-card-bg)] border border-[var(--brand-card-border)] text-xs font-mono text-[var(--brand-text-secondary)] break-all"
                  >
                    {t.uid}{t.label ? ` (${t.label})` : ''}
                  </li>
                ))}
              </ul>
            )}
            {matchedInList && onOpenSpool && canEdit && matchedInList.org_write_allowed !== false && (
              <div className="pt-1">
                <button
                  type="button"
                  onClick={() => onOpenSpool(matchedInList)}
                  className="px-3 py-1.5 rounded-md bg-[var(--brand-primary)] hover:opacity-90 text-white text-xs font-medium"
                >
                  Open spool
                </button>
              </div>
            )}
          </div>
        )}

        {unknownUid && (
          <div className="p-3 rounded-md bg-[var(--brand-input-bg)] border border-[var(--brand-card-border)] space-y-3">
            <p className="text-sm text-[var(--brand-text-secondary)]">
              No spool is linked to tag <span className="font-mono break-all">{unknownUid.toUpperCase()}</span>.
            </p>
            {canEdit && !showLinkPicker && (
              <button
                type="button"
                onClick={() => setShowLinkPicker(true)}
                className="px-3 py-1.5 rounded-md bg-[var(--brand-primary)] hover:opacity-90 text-white text-xs font-medium"
              >
                Link this tag to a spool
              </button>
            )}
            {canEdit && showLinkPicker && (
              <div className="space-y-2">
                {editableSpools.length > 0 ? (
                  <>
                    <div>
                      <label htmlFor="link-unknown-spool" className="block text-xs text-[var(--brand-text-muted)] mb-1">
                        Choose a spool
                      </label>
                      <select
                        id="link-unknown-spool"
                        value={linkSpoolId}
                        onChange={e => setLinkSpoolId(e.target.value)}
                        className="w-full bg-[var(--brand-card-bg)] border border-[var(--brand-card-border)] rounded-md px-2.5 py-1.5 text-xs text-[var(--brand-text-primary)]"
                      >
                        {editableSpools.map(s => (
                          <option key={s.id} value={String(s.id)}>
                            {`${s.filament_brand || ''} ${s.filament_name || ''}`.trim() || `Spool #${s.id}`} ({s.qr_code || `#${s.id}`})
                          </option>
                        ))}
                      </select>
                    </div>
                    <div>
                      <label htmlFor="link-unknown-label" className="block text-xs text-[var(--brand-text-muted)] mb-1">
                        Label (optional)
                      </label>
                      <input
                        id="link-unknown-label"
                        type="text"
                        maxLength={40}
                        value={linkLabel}
                        onChange={e => setLinkLabel(e.target.value)}
                        placeholder="e.g. Rim sticker"
                        className="w-full bg-[var(--brand-card-bg)] border border-[var(--brand-card-border)] rounded-md px-2.5 py-1.5 text-xs text-[var(--brand-text-primary)]"
                      />
                    </div>
                    <div className="flex flex-wrap gap-2">
                      <button
                        type="button"
                        disabled={busy || !linkSpoolId}
                        onClick={handleLinkToSpool}
                        className="px-3 py-1.5 rounded-md bg-[var(--brand-primary)] hover:opacity-90 text-white text-xs font-medium disabled:opacity-50"
                      >
                        Link tag
                      </button>
                      <button
                        type="button"
                        onClick={() => setShowLinkPicker(false)}
                        className="px-3 py-1.5 rounded-md bg-[var(--brand-card-bg)] border border-[var(--brand-card-border)] text-[var(--brand-text-secondary)] text-xs"
                      >
                        Cancel
                      </button>
                    </div>
                  </>
                ) : (
                  <p className="text-xs text-[var(--brand-text-muted)]">No editable spools available to link.</p>
                )}
              </div>
            )}
          </div>
        )}
      </div>
    </Modal>
  )
}
