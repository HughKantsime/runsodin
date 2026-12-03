import { useCallback, useEffect, useMemo, useRef, useState } from 'react'
import {
  spoolman as spoolmanApi,
  type SpoolmanImportPreview,
  type SpoolmanImportResult,
} from '../../api'
import { Button, Modal } from '../ui'
import { materialLabel } from '../../utils/shared'

interface SpoolmanImportModalProps {
  onClose: () => void
  onImported: () => void
}

type Step = 'preview' | 'confirm' | 'result'

export default function SpoolmanImportModal({ onClose, onImported }: SpoolmanImportModalProps) {
  const [step, setStep] = useState<Step>('preview')
  const [includeArchived, setIncludeArchived] = useState(false)
  const [importCustomFields, setImportCustomFields] = useState(true)
  const [loading, setLoading] = useState(true)
  const [submitting, setSubmitting] = useState(false)
  const [preview, setPreview] = useState<SpoolmanImportPreview | null>(null)
  const [selectedIds, setSelectedIds] = useState<Set<number>>(new Set())
  const [error, setError] = useState<string | null>(null)
  const [staleSnapshot, setStaleSnapshot] = useState(false)
  const [result, setResult] = useState<SpoolmanImportResult | null>(null)

  const latestRequest = useRef(0)
  const previousNewIds = useRef(new Set<number>())

  const loadPreview = useCallback(async (archived: boolean) => {
    const request = ++latestRequest.current
    setLoading(true)
    setError(null)
    setStaleSnapshot(false)
    try {
      const data = await spoolmanApi.previewImport({ include_archived: archived })
      if (request !== latestRequest.current) return
      const ids = data.new.map(row => row.spoolman_spool_id)
      const previous = previousNewIds.current
      setSelectedIds(selected => new Set(ids.filter(id => !previous.has(id) || selected.has(id))))
      previousNewIds.current = new Set(ids)
      setPreview(data)
      setStep('preview')
    } catch (err: any) {
      if (request !== latestRequest.current) return
      setPreview(null)
      setError(err?.message || 'Failed to preview spools from Spoolman.')
    } finally {
      if (request === latestRequest.current) setLoading(false)
    }
  }, [])

  useEffect(() => {
    loadPreview(includeArchived)
    return () => { latestRequest.current++ }
  }, [includeArchived, loadPreview])

  const toggleRow = (id: number) => {
    setSelectedIds(prev => {
      const next = new Set(prev)
      if (next.has(id)) next.delete(id)
      else next.add(id)
      return next
    })
  }

  const toggleAllNew = () => {
    if (!preview) return
    setSelectedIds(prev =>
      prev.size === preview.new.length
        ? new Set()
        : new Set(preview.new.map(row => row.spoolman_spool_id)),
    )
  }

  const selectedFilamentsToCreate = useMemo(() => {
    if (!preview) return []
    const neededKeys = new Set(
      preview.new
        .filter(row => selectedIds.has(row.spoolman_spool_id) && row.filament_create_key)
        .map(row => row.filament_create_key as string),
    )
    return preview.filaments_to_create.filter(fil => neededKeys.has(fil.key))
  }, [preview, selectedIds])

  const fields = preview?.custom_fields
  const hasFields = fields && (fields.spool.length > 0 || fields.filament.length > 0)

  const handleConfirm = async () => {
    if (!preview || submitting) return
    setSubmitting(true)
    setError(null)
    setStaleSnapshot(false)
    try {
      const orderedIds = preview.new
        .filter(row => selectedIds.has(row.spoolman_spool_id))
        .map(row => row.spoolman_spool_id)
      const res = await spoolmanApi.confirmImport({
        snapshot: preview.snapshot,
        spool_ids: orderedIds,
        include_archived: preview.include_archived,
        ...(hasFields && { custom_fields: importCustomFields }),
      })
      setResult(res)
      setStep('result')
      onImported()
    } catch (err: any) {
      const message = err?.message || 'Failed to import spools from Spoolman.'
      setError(message)
      if (err?.status === 409 || /preview again/i.test(message)) {
        setStaleSnapshot(true)
      }
    } finally {
      setSubmitting(false)
    }
  }

  return (
    <Modal isOpen={true} onClose={onClose} title="Import from Spoolman" size="xl">
      <div className="space-y-4 min-w-0">
        {loading && (
          <p className="text-sm text-[var(--brand-text-muted)] py-6 text-center">
            Loading spools from Spoolman...
          </p>
        )}

        {!loading && error && (
          <div
            role="alert"
            className="p-3 rounded-md bg-red-500/10 border border-red-500/30 text-sm text-red-200 space-y-2"
          >
            <p className="break-words">{error}</p>
            {(staleSnapshot || !preview) && (
              <Button variant="secondary" size="sm" onClick={() => loadPreview(includeArchived)}>
                Preview again
              </Button>
            )}
          </div>
        )}

        {!loading && preview && step === 'preview' && (
          <>
            <div className="flex flex-col sm:flex-row sm:items-center sm:justify-between gap-2">
              <label className="flex items-center gap-2 text-sm text-[var(--brand-text-secondary)] min-h-[44px] sm:min-h-0 cursor-pointer">
                <input
                  type="checkbox"
                  checked={includeArchived}
                  onChange={e => setIncludeArchived(e.target.checked)}
                />
                <span>Include archived spools</span>
              </label>
              <Button variant="secondary" size="sm" onClick={() => loadPreview(includeArchived)}>
                Refresh preview
              </Button>
            </div>

            <div className="grid grid-cols-2 sm:grid-cols-4 gap-2 text-center">
              <div className="p-2 rounded-md bg-[var(--brand-input-bg)] border border-[var(--brand-card-border)]">
                <div className="text-lg font-semibold text-[var(--brand-text-primary)]">{preview.totals.new}</div>
                <div className="text-xs text-[var(--brand-text-muted)]">New spools</div>
              </div>
              <div className="p-2 rounded-md bg-[var(--brand-input-bg)] border border-[var(--brand-card-border)]">
                <div className="text-lg font-semibold text-[var(--brand-text-primary)]">{preview.totals.filaments_to_create}</div>
                <div className="text-xs text-[var(--brand-text-muted)]">Filaments to create</div>
              </div>
              <div className="p-2 rounded-md bg-[var(--brand-input-bg)] border border-[var(--brand-card-border)]">
                <div className="text-lg font-semibold text-[var(--brand-text-primary)]">
                  {preview.totals.linked + preview.totals.linked_elsewhere}
                </div>
                <div className="text-xs text-[var(--brand-text-muted)]">Already linked</div>
              </div>
              <div className="p-2 rounded-md bg-[var(--brand-input-bg)] border border-[var(--brand-card-border)]">
                <div className="text-lg font-semibold text-[var(--brand-text-primary)]">{preview.totals.skipped}</div>
                <div className="text-xs text-[var(--brand-text-muted)]">Skipped</div>
              </div>
            </div>

            {preview.ignored_values > 0 && (
              <p className="text-xs text-[var(--brand-text-muted)]">
                {preview.ignored_values} out-of-range or unsupported value{preview.ignored_values === 1 ? '' : 's'} from Spoolman will be ignored.
              </p>
            )}

            {hasFields && (
              <section className="space-y-2 min-w-0 text-sm">
                <h3 className="font-medium">Custom fields</h3>
                <label className="flex items-center gap-2 min-h-[44px] sm:min-h-0 cursor-pointer">
                  <input type="checkbox" checked={importCustomFields} onChange={e => setImportCustomFields(e.target.checked)} />
                  Import custom field values
                </label>
                {(['spool', 'filament'] as const).map(entity => fields[entity].length > 0 && (
                  <div key={entity}>
                    <h4 className="font-medium">{entity === 'spool' ? 'Spool fields' : 'Filament fields'}</h4>
                    <ul className="space-y-1 [overflow-wrap:anywhere]">
                      {fields[entity].map(field => (
                        <li key={field.spoolman_key}>
                          {field.spoolman_key}
                          {field.status === 'mapped'
                            ? ` → ${field.label}, ${field.usable} ${field.usable === 1 ? 'value' : 'values'}`
                            : ' — No custom field with this key. Add one in Settings, Custom fields, then preview again.'}
                          {field.not_usable > 0 && (
                            <p>{field.not_usable} {field.not_usable === 1 ? 'value does' : 'values do'} not fit the field's type and will be skipped.</p>
                          )}
                        </li>
                      ))}
                    </ul>
                  </div>
                ))}
                {fields.truncated && <p>Only the first 100 field names are shown for each list.</p>}
                <p>Spools already linked are not changed.</p>
              </section>
            )}

            {/* New spools */}
            <section className="space-y-2 min-w-0">
              <div className="flex flex-wrap items-center justify-between gap-2">
                <h3 className="text-sm font-medium text-[var(--brand-text-primary)]">
                  New spools ({preview.new.length})
                </h3>
                {preview.new.length > 0 && (
                  <label className="flex items-center gap-2 text-xs text-[var(--brand-text-muted)] min-h-[44px] sm:min-h-0 cursor-pointer">
                    <input
                      type="checkbox"
                      checked={selectedIds.size === preview.new.length}
                      onChange={toggleAllNew}
                    />
                    <span>Select all new</span>
                  </label>
                )}
              </div>

              {preview.new.length === 0 ? (
                <p className="text-sm text-[var(--brand-text-muted)]">
                  No new spools to import.
                </p>
              ) : (
                <div className="overflow-x-auto max-h-60 overflow-y-auto border border-[var(--brand-card-border)] rounded-md">
                  <table className="w-full text-left text-xs sm:text-sm">
                    <thead className="bg-[var(--brand-input-bg)] text-[var(--brand-text-muted)]">
                      <tr>
                        <th scope="col" className="p-2 w-10"><span className="sr-only">Select</span></th>
                        <th scope="col" className="p-2">Spool</th>
                        <th scope="col" className="p-2">Remaining now</th>
                        <th scope="col" className="p-2">Filament</th>
                      </tr>
                    </thead>
                    <tbody className="divide-y divide-[var(--brand-card-border)]">
                      {preview.new.map(row => (
                        <tr key={row.spoolman_spool_id} className="align-top">
                          <td className="p-2">
                            <input
                              type="checkbox"
                              aria-label={`Select Spoolman spool ${row.spoolman_spool_id}`}
                              checked={selectedIds.has(row.spoolman_spool_id)}
                              onChange={() => toggleRow(row.spoolman_spool_id)}
                            />
                          </td>
                          <td className="p-2 min-w-0">
                            <div className="flex items-center gap-2 min-w-0">
                              {row.color_hex && (
                                <span
                                  className="w-3.5 h-3.5 rounded-full border border-[var(--brand-card-border)] shrink-0"
                                  style={{ backgroundColor: `#${row.color_hex}` }}
                                />
                              )}
                              <span className="font-medium text-[var(--brand-text-primary)] break-words">
                                #{row.spoolman_spool_id} {row.brand} {row.name}
                              </span>
                            </div>
                            <div className="text-xs text-[var(--brand-text-muted)] break-words">
                              {materialLabel(row.material)}
                              {row.storage_location ? ` · ${row.storage_location}` : ''}
                              {row.archived ? ' · Archived' : ''}
                            </div>
                          </td>
                          <td className="p-2 whitespace-nowrap text-[var(--brand-text-secondary)]">
                            {Math.round(row.remaining_weight_g)}g / {Math.round(row.initial_weight_g)}g
                          </td>
                          <td className="p-2 text-xs text-[var(--brand-text-muted)] break-words">
                            {row.filament_action === 'create' ? 'Create new filament' : `Use ${row.filament_label}`}
                          </td>
                        </tr>
                      ))}
                    </tbody>
                  </table>
                </div>
              )}
            </section>

            {/* Filaments to be created */}
            {selectedFilamentsToCreate.length > 0 && (
              <section className="space-y-1.5 min-w-0">
                <h3 className="text-sm font-medium text-[var(--brand-text-primary)]">
                  Filaments to be created ({selectedFilamentsToCreate.length})
                </h3>
                <ul className="space-y-1 max-h-32 overflow-y-auto text-xs text-[var(--brand-text-secondary)] border border-[var(--brand-card-border)] rounded-md p-2">
                  {selectedFilamentsToCreate.map(fil => (
                    <li key={fil.key} className="flex items-center gap-2 break-words">
                      {fil.color_hex && (
                        <span
                          className="w-3 h-3 rounded-full border border-[var(--brand-card-border)] shrink-0"
                          style={{ backgroundColor: `#${fil.color_hex}` }}
                        />
                      )}
                      <span>
                        {fil.brand} {fil.name} ({materialLabel(fil.material)})
                      </span>
                    </li>
                  ))}
                </ul>
              </section>
            )}

            {/* Already linked */}
            {(preview.linked.length > 0 || preview.totals.linked_elsewhere > 0) && (
              <section className="space-y-1.5 min-w-0">
                <h3 className="text-sm font-medium text-[var(--brand-text-primary)]">
                  Already linked ({preview.linked.length + preview.totals.linked_elsewhere})
                </h3>
                {preview.totals.linked_elsewhere > 0 && (
                  <p className="text-xs text-[var(--brand-text-muted)]">
                    {preview.totals.linked_elsewhere} spool{preview.totals.linked_elsewhere === 1 ? '' : 's'} linked in another organization.
                  </p>
                )}
                {preview.linked.length > 0 && (
                  <ul className="space-y-1 max-h-28 overflow-y-auto text-xs text-[var(--brand-text-muted)] border border-[var(--brand-card-border)] rounded-md p-2">
                    {preview.linked.map(row => (
                      <li key={row.spoolman_spool_id} className="break-words">
                        Spoolman #{row.spoolman_spool_id}
                        {row.brand || row.name ? ` · ${[row.brand, row.name].filter(Boolean).join(' ')}` : ''}
                        {' '}— linked to {row.odin_qr_code || `spool #${row.odin_spool_id}`}
                      </li>
                    ))}
                  </ul>
                )}
              </section>
            )}

            {/* Skipped */}
            {preview.skipped.length > 0 && (
              <section className="space-y-1.5 min-w-0">
                <h3 className="text-sm font-medium text-[var(--brand-text-primary)]">
                  Skipped ({preview.skipped.length})
                </h3>
                <ul className="space-y-1 max-h-32 overflow-y-auto text-xs text-[var(--brand-text-muted)] border border-[var(--brand-card-border)] rounded-md p-2">
                  {preview.skipped.map((row, index) => (
                    <li key={`${row.spoolman_spool_id ?? 'none'}-${index}`} className="break-words">
                      {row.spoolman_spool_id != null ? `Spoolman #${row.spoolman_spool_id}` : 'Unknown spool'}
                      {row.brand || row.name ? ` (${[row.brand, row.name].filter(Boolean).join(' ')})` : ''}
                      {': '}
                      {row.reason}
                    </li>
                  ))}
                </ul>
              </section>
            )}

            <div data-modal-footer className="flex flex-col-reverse sm:flex-row gap-2 sm:justify-end pt-2">
              <Button variant="secondary" onClick={onClose}>Cancel</Button>
              <Button
                disabled={selectedIds.size === 0}
                onClick={() => {
                  setError(null)
                  setStaleSnapshot(false)
                  setStep('confirm')
                }}
              >
                Continue ({selectedIds.size})
              </Button>
            </div>
          </>
        )}

        {!loading && preview && step === 'confirm' && (
          <div className="space-y-4">
            <p className="text-sm text-[var(--brand-text-secondary)]">
              Ready to import <strong>{selectedIds.size}</strong> spool{selectedIds.size === 1 ? '' : 's'}
              {selectedFilamentsToCreate.length > 0
                ? ` and create ${selectedFilamentsToCreate.length} new filament${selectedFilamentsToCreate.length === 1 ? '' : 's'}`
                : ''}.
              Existing ODIN spools and filaments will not be changed.
            </p>
            <p className="text-sm text-[var(--brand-text-secondary)]">
              Remaining weights are read again when you import.
            </p>
            <div className="p-3 rounded-md bg-[var(--brand-input-bg)] border border-[var(--brand-card-border)] text-sm text-[var(--brand-text-primary)]">
              ODIN will report print usage on these spools back to Spoolman.
            </div>
            <div data-modal-footer className="flex flex-col-reverse sm:flex-row gap-2 sm:justify-end pt-2">
              <Button variant="secondary" disabled={submitting} onClick={() => setStep('preview')}>
                Back
              </Button>
              <Button disabled={submitting || selectedIds.size === 0} onClick={handleConfirm}>
                {submitting ? 'Importing...' : 'Import spools'}
              </Button>
            </div>
          </div>
        )}

        {!loading && result && step === 'result' && (
          <div className="space-y-4">
            <p className="text-sm text-[var(--brand-text-primary)] font-medium">
              Spoolman import complete.
            </p>
            <div className="grid grid-cols-2 sm:grid-cols-4 gap-2 text-center">
              <div className="p-2 rounded-md bg-[var(--brand-input-bg)] border border-[var(--brand-card-border)]">
                <div className="text-lg font-semibold text-[var(--brand-text-primary)]">{result.created_spools}</div>
                <div className="text-xs text-[var(--brand-text-muted)]">Spools created</div>
              </div>
              <div className="p-2 rounded-md bg-[var(--brand-input-bg)] border border-[var(--brand-card-border)]">
                <div className="text-lg font-semibold text-[var(--brand-text-primary)]">{result.created_filaments}</div>
                <div className="text-xs text-[var(--brand-text-muted)]">Filaments created</div>
              </div>
              <div className="p-2 rounded-md bg-[var(--brand-input-bg)] border border-[var(--brand-card-border)]">
                <div className="text-lg font-semibold text-[var(--brand-text-primary)]">
                  {result.linked + result.linked_elsewhere}
                </div>
                <div className="text-xs text-[var(--brand-text-muted)]">Already linked</div>
              </div>
              <div className="p-2 rounded-md bg-[var(--brand-input-bg)] border border-[var(--brand-card-border)]">
                <div className="text-lg font-semibold text-[var(--brand-text-primary)]">{result.skipped}</div>
                <div className="text-xs text-[var(--brand-text-muted)]">Skipped</div>
              </div>
            </div>
            <div data-modal-footer className="flex justify-end pt-2">
              <Button onClick={onClose}>Done</Button>
            </div>
          </div>
        )}
      </div>
    </Modal>
  )
}
