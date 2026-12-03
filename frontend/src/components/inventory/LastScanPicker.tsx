import { useEffect, useRef, useState } from 'react'
import { spoolTags } from '../../api'
import type { TagScanEntry } from '../../types/inventory'

interface LastScanPickerProps {
  orgId: number | null
  disabled: boolean
  onUse: (uid: string) => void
}

export default function LastScanPicker({ orgId, disabled, onUse }: LastScanPickerProps) {
  const [open, setOpen] = useState(false)
  const [loading, setLoading] = useState(false)
  const [readers, setReaders] = useState<TagScanEntry[]>([])
  const [selected, setSelected] = useState('')
  const [error, setError] = useState('')
  const mounted = useRef(false)
  useEffect(() => {
    mounted.current = true
    return () => { mounted.current = false }
  }, [])

  async function refresh(useSelected: boolean) {
    setLoading(true)
    setError('')
    try {
      const latest = await spoolTags.lastScan(undefined, orgId)
      if (!mounted.current) return
      const entries = latest?.readers ?? (latest ? [latest] : [])
      const match = entries.find(entry => entry.reader_id === selected)
      setReaders(entries)
      setSelected(match?.reader_id ?? entries[0]?.reader_id ?? '')
      if (useSelected) {
        if (match) onUse(match.uid)
        else setError('That reader no longer has a recent scan.')
      }
    } catch (err) {
      if (mounted.current) setError(err instanceof Error ? err.message : 'Could not check recent reader scans.')
    } finally {
      if (mounted.current) setLoading(false)
    }
  }

  return (
    <div className="space-y-2">
      <button type="button" aria-expanded={open} disabled={disabled || loading}
        className="text-xs text-[var(--brand-primary)] underline disabled:opacity-50"
        onClick={() => {
          setOpen(!open)
          if (!open) void refresh(false)
        }}>
        Use the last scan from a reader
      </button>
      {open && (
        <div className="space-y-2">
          {error && <p role="alert" className="text-xs text-red-400">{error}</p>}
          {loading ? <p className="text-xs">Checking readers…</p> : readers.length > 0 ? (
            <div className="flex flex-wrap gap-2">
              <select aria-label="Reader" value={selected} onChange={event => setSelected(event.target.value)}
                className="flex-1 min-w-0 bg-[var(--brand-input-bg)] border border-[var(--brand-card-border)] rounded-md px-2.5 py-1.5 text-xs">
                {readers.map(reader => <option key={reader.reader_id} value={reader.reader_id}>{reader.reader_id} ({reader.uid})</option>)}
              </select>
              <button type="button" disabled={disabled} onClick={() => void refresh(true)}
                className="px-3 py-1.5 rounded-md bg-[var(--brand-primary)] text-white text-xs font-medium">
                Use last scan
              </button>
            </div>
          ) : !error && <p className="text-xs text-[var(--brand-text-muted)]">No reader scans in the last 60 seconds.</p>}
        </div>
      )}
    </div>
  )
}
