import { requestMessage } from '../../i18n/requestError'
import { useTranslation } from '../../contexts/I18nContext'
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
  const { t } = useTranslation()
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
      setError(requestMessage(err, t) || t('spoolImport.preview_error'))
    } finally {
      if (request === latestRequest.current) setLoading(false)
    }
  }, [t])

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
      const message = requestMessage(err, t) || t('spoolImport.import_error')
      setError(message)
      if (err?.status === 409 || /preview again/i.test(err?.message ?? '')) {
        setStaleSnapshot(true)
      }
    } finally {
      setSubmitting(false)
    }
  }

  const count = selectedIds.size
  const [before, after] = (selectedFilamentsToCreate.length
    ? t('spoolImport.ready_create', { count, filaments: t('spoolImport.filaments', { count: selectedFilamentsToCreate.length }) })
    : t('spoolImport.ready', { count })).split('{number}')

  return (
    <Modal closeLabel={t('common.close')} isOpen={true} onClose={onClose} title={t('spools.import')} size="xl">
      <div className="space-y-4 min-w-0 [overflow-wrap:anywhere]">
        {loading && (
          <p className="text-sm text-[var(--brand-text-muted)] py-6 text-center">
            {t('spoolImport.loading')}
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
                {t('spoolImport.again')}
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
                <span>{t('spoolImport.archived')}</span>
              </label>
              <Button variant="secondary" size="sm" onClick={() => loadPreview(includeArchived)}>
                {t('spoolImport.refresh')}
              </Button>
            </div>

            <div className="grid grid-cols-2 sm:grid-cols-4 gap-2 text-center">
              <div className="p-2 rounded-md bg-[var(--brand-input-bg)] border border-[var(--brand-card-border)]">
                <div className="text-lg font-semibold text-[var(--brand-text-primary)]">{preview.totals.new}</div>
                <div className="text-xs text-[var(--brand-text-muted)]">{t('spoolImport.new')}</div>
              </div>
              <div className="p-2 rounded-md bg-[var(--brand-input-bg)] border border-[var(--brand-card-border)]">
                <div className="text-lg font-semibold text-[var(--brand-text-primary)]">{preview.totals.filaments_to_create}</div>
                <div className="text-xs text-[var(--brand-text-muted)]">{t('spoolImport.to_create')}</div>
              </div>
              <div className="p-2 rounded-md bg-[var(--brand-input-bg)] border border-[var(--brand-card-border)]">
                <div className="text-lg font-semibold text-[var(--brand-text-primary)]">
                  {preview.totals.linked + preview.totals.linked_elsewhere}
                </div>
                <div className="text-xs text-[var(--brand-text-muted)]">{t('spoolImport.linked')}</div>
              </div>
              <div className="p-2 rounded-md bg-[var(--brand-input-bg)] border border-[var(--brand-card-border)]">
                <div className="text-lg font-semibold text-[var(--brand-text-primary)]">{preview.totals.skipped}</div>
                <div className="text-xs text-[var(--brand-text-muted)]">{t('spoolImport.skipped')}</div>
              </div>
            </div>

            {preview.ignored_values > 0 && (
              <p className="text-xs text-[var(--brand-text-muted)]">
                {t('spoolImport.ignored', { count: preview.ignored_values })}
              </p>
            )}

            {hasFields && (
              <section className="space-y-2 min-w-0 text-sm">
                <h3 className="font-medium">{t('spoolImport.custom')}</h3>
                <label className="flex items-center gap-2 min-h-[44px] sm:min-h-0 cursor-pointer">
                  <input type="checkbox" checked={importCustomFields} onChange={e => setImportCustomFields(e.target.checked)} />
                  {t('spoolImport.import_custom')}
                </label>
                {(['spool', 'filament'] as const).map(entity => fields[entity].length > 0 && (
                  <div key={entity}>
                    <h4 className="font-medium">{entity === 'spool' ? t('spoolImport.spool_fields') : t('spoolImport.filament_fields')}</h4>
                    <ul className="space-y-1 [overflow-wrap:anywhere]">
                      {fields[entity].map(field => (
                        <li key={field.spoolman_key}>
                          {field.spoolman_key}
                          {field.status === 'mapped'
                            ? t('spoolImport.mapped', { label: field.label, count: field.usable })
                            : t('spoolImport.missing')}
                          {field.not_usable > 0 && (
                            <p>{t('spoolImport.invalid', { count: field.not_usable })}</p>
                          )}
                        </li>
                      ))}
                    </ul>
                  </div>
                ))}
                {fields.truncated && <p>{t('spoolImport.truncated')}</p>}
                <p>{t('spoolImport.unchanged')}</p>
              </section>
            )}

            {/* New spools */}
            <section className="space-y-2 min-w-0">
              <div className="flex flex-wrap items-center justify-between gap-2">
                <h3 className="text-sm font-medium text-[var(--brand-text-primary)]">
                  {t('spoolImport.new')} ({preview.new.length})
                </h3>
                {preview.new.length > 0 && (
                  <label className="flex items-center gap-2 text-xs text-[var(--brand-text-muted)] min-h-[44px] sm:min-h-0 cursor-pointer">
                    <input
                      type="checkbox"
                      checked={selectedIds.size === preview.new.length}
                      onChange={toggleAllNew}
                    />
                    <span>{t('spoolImport.select_all')}</span>
                  </label>
                )}
              </div>

              {preview.new.length === 0 ? (
                <p className="text-sm text-[var(--brand-text-muted)]">
                  {t('spoolImport.none')}
                </p>
              ) : (
                <div className="overflow-x-auto max-h-60 overflow-y-auto border border-[var(--brand-card-border)] rounded-md">
                  <table className="w-full text-left text-xs sm:text-sm">
                    <thead className="bg-[var(--brand-input-bg)] text-[var(--brand-text-muted)]">
                      <tr>
                        <th scope="col" className="p-2 w-10"><span className="sr-only">{t('spoolImport.select')}</span></th>
                        <th scope="col" className="p-2">{t('stock.spool')}</th>
                        <th scope="col" className="p-2">{t('spoolImport.remaining')}</th>
                        <th scope="col" className="p-2">{t('slot.filament')}</th>
                      </tr>
                    </thead>
                    <tbody className="divide-y divide-[var(--brand-card-border)]">
                      {preview.new.map(row => (
                        <tr key={row.spoolman_spool_id} className="align-top">
                          <td className="p-2">
                            <input
                              type="checkbox"
                              aria-label={t('spoolImport.select_spool', { id: row.spoolman_spool_id })}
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
                              {row.archived ? t('spoolImport.archived_state') : ''}
                            </div>
                          </td>
                          <td className="p-2 whitespace-nowrap text-[var(--brand-text-secondary)]">
                            {Math.round(row.remaining_weight_g)}g / {Math.round(row.initial_weight_g)}g
                          </td>
                          <td className="p-2 text-xs text-[var(--brand-text-muted)] break-words">
                            {row.filament_action === 'create' ? t('spoolImport.create') : t('spoolImport.use', { name: row.filament_label })}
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
                  {t('spoolImport.creating', { count: selectedFilamentsToCreate.length })}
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
                  {t('spoolImport.linked')} ({preview.linked.length + preview.totals.linked_elsewhere})
                </h3>
                {preview.totals.linked_elsewhere > 0 && (
                  <p className="text-xs text-[var(--brand-text-muted)]">
                    {t('spoolImport.elsewhere', { count: preview.totals.linked_elsewhere })}
                  </p>
                )}
                {preview.linked.length > 0 && (
                  <ul className="space-y-1 max-h-28 overflow-y-auto text-xs text-[var(--brand-text-muted)] border border-[var(--brand-card-border)] rounded-md p-2">
                    {preview.linked.map(row => (
                      <li key={row.spoolman_spool_id} className="break-words">
                        {t('spoolImport.linked_to', {
                          source: `Spoolman #${row.spoolman_spool_id}${row.brand || row.name ? ` · ${[row.brand, row.name].filter(Boolean).join(' ')}` : ''}`,
                          target: row.odin_qr_code || t('spoolImport.target', { id: row.odin_spool_id }),
                        })}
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
                  {t('spoolImport.skipped')} ({preview.skipped.length})
                </h3>
                <ul className="space-y-1 max-h-32 overflow-y-auto text-xs text-[var(--brand-text-muted)] border border-[var(--brand-card-border)] rounded-md p-2">
                  {preview.skipped.map((row, index) => (
                    <li key={`${row.spoolman_spool_id ?? 'none'}-${index}`} className="break-words">
                      {row.spoolman_spool_id != null ? `Spoolman #${row.spoolman_spool_id}` : t('spoolImport.unknown')}
                      {row.brand || row.name ? ` (${[row.brand, row.name].filter(Boolean).join(' ')})` : ''}
                      {': '}
                      {row.reason}
                    </li>
                  ))}
                </ul>
              </section>
            )}

            <div data-modal-footer className="flex flex-col-reverse sm:flex-row gap-2 sm:justify-end pt-2">
              <Button variant="secondary" onClick={onClose}>{t('common.cancel')}</Button>
              <Button
                disabled={selectedIds.size === 0}
                onClick={() => {
                  setError(null)
                  setStaleSnapshot(false)
                  setStep('confirm')
                }}
              >
                {t('spoolImport.continue', { count: selectedIds.size })}
              </Button>
            </div>
          </>
        )}

        {!loading && preview && step === 'confirm' && (
          <div className="space-y-4">
            <p className="text-sm text-[var(--brand-text-secondary)]">
              {before}<strong>{count}</strong>{after} {t('spoolImport.preserve')}
            </p>
            <p className="text-sm text-[var(--brand-text-secondary)]">
              {t('spoolImport.weights')}
            </p>
            <div className="p-3 rounded-md bg-[var(--brand-input-bg)] border border-[var(--brand-card-border)] text-sm text-[var(--brand-text-primary)]">
              {t('spoolImport.report')}
            </div>
            <div data-modal-footer className="flex flex-col-reverse sm:flex-row gap-2 sm:justify-end pt-2">
              <Button variant="secondary" disabled={submitting} onClick={() => setStep('preview')}>
                {t('common.back')}
              </Button>
              <Button disabled={submitting || selectedIds.size === 0} onClick={handleConfirm}>
                {submitting ? t('spoolImport.importing') : t('spoolImport.import')}
              </Button>
            </div>
          </div>
        )}

        {!loading && result && step === 'result' && (
          <div className="space-y-4">
            <p className="text-sm text-[var(--brand-text-primary)] font-medium">
              {t('spoolImport.complete')}
            </p>
            <div className="grid grid-cols-2 sm:grid-cols-4 gap-2 text-center">
              <div className="p-2 rounded-md bg-[var(--brand-input-bg)] border border-[var(--brand-card-border)]">
                <div className="text-lg font-semibold text-[var(--brand-text-primary)]">{result.created_spools}</div>
                <div className="text-xs text-[var(--brand-text-muted)]">{t('spoolImport.created')}</div>
              </div>
              <div className="p-2 rounded-md bg-[var(--brand-input-bg)] border border-[var(--brand-card-border)]">
                <div className="text-lg font-semibold text-[var(--brand-text-primary)]">{result.created_filaments}</div>
                <div className="text-xs text-[var(--brand-text-muted)]">{t('spoolImport.created_filaments')}</div>
              </div>
              <div className="p-2 rounded-md bg-[var(--brand-input-bg)] border border-[var(--brand-card-border)]">
                <div className="text-lg font-semibold text-[var(--brand-text-primary)]">
                  {result.linked + result.linked_elsewhere}
                </div>
                <div className="text-xs text-[var(--brand-text-muted)]">{t('spoolImport.linked')}</div>
              </div>
              <div className="p-2 rounded-md bg-[var(--brand-input-bg)] border border-[var(--brand-card-border)]">
                <div className="text-lg font-semibold text-[var(--brand-text-primary)]">{result.skipped}</div>
                <div className="text-xs text-[var(--brand-text-muted)]">{t('spoolImport.skipped')}</div>
              </div>
            </div>
            <div data-modal-footer className="flex justify-end pt-2">
              <Button onClick={onClose}>{t('common.done')}</Button>
            </div>
          </div>
        )}
      </div>
    </Modal>
  )
}
