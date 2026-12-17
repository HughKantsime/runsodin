import { useTranslation } from '../../contexts/I18nContext'
import { detectionCode } from './visionLabels'
import { requestMessage } from '../../i18n/requestError'
import { useEffect, useRef, useState } from 'react'
import { useQuery, useQueryClient } from '@tanstack/react-query'
import { auth, training, type TrainingFrame } from '../../api'
import type { User } from '../../types'
import { canDo } from '../../permissions'
import { Button, Modal } from '../ui'
import BoundedVisionImage from './BoundedVisionImage'
import { boundedBytes, imageBudget, maintenanceAudience, MiB, type Preview } from './maintenanceMedia'

export default function TrainingDataset({ initialId }: { initialId?: number }) {
  const { t } = useTranslation()
  const client = useQueryClient()
  const { data: principal } = useQuery<User | null>({ queryKey: ['auth', 'me'], queryFn: auth.me, enabled: false })
  const audience = maintenanceAudience(principal)
  const [page, setPage] = useState(0), [layout, setLayout] = useState('grid'), [filter, setFilter] = useState('all')
  const [selection, setSelection] = useState<{ row: TrainingFrame; audience: string } | null>(null)
  const [image, setImage] = useState<Preview | null>(null), [previewRevision, setPreviewRevision] = useState(0)
  const [label, setLabel] = useState(''), [box, setBox] = useState(['', '', '', ''])
  const [error, setError] = useState(''), [blocked, setBlocked] = useState(false), [busy, setBusy] = useState(false), [exporting, setExporting] = useState(false)
  const generation = useRef(0), pending = useRef<number | null>(null), exportRequest = useRef<AbortController | null>(null)
  const liveAudience = useRef(audience); if (liveAudience.current !== audience) { liveAudience.current = audience; generation.current++; pending.current = null; exportRequest.current?.abort() }
  const current = (owner: string) => !!owner && maintenanceAudience(client.getQueryData<User | null>(['auth', 'me'])) === owner
  const query = useQuery({ queryKey: ['vision-training', audience, page, filter], queryFn: () => training.list(page * 25, filter === 'all' ? undefined : filter === 'labeled'), enabled: !!audience })
  const rows = query.data || []
  const selected = selection?.audience === audience ? selection.row : null
  const close = () => { generation.current++; pending.current = null; setBusy(false); setSelection(null); setImage(null); setError(''); setBlocked(false) }
  useEffect(() => { close(); setPage(0); setExporting(false); return () => { generation.current++; exportRequest.current?.abort(); imageBudget.clear(audience) } }, [audience])
  const direct = useQuery({ queryKey: ['vision-training-selection', audience, initialId], queryFn: () => training.getFrame(initialId!), enabled: !!audience && !!initialId })
  const autoOpened = useRef('')
  useEffect(() => { if (initialId && direct.data && autoOpened.current !== `${audience}:${initialId}`) { autoOpened.current = `${audience}:${initialId}`; setSelection({ row: direct.data, audience }) } }, [initialId, direct.data, audience])
  useEffect(() => { setImage(null); setLabel(selected?.annotation?.class || ''); setBox(Array.isArray(selected?.annotation?.bbox) && selected.annotation.bbox.length === 4 ? selected.annotation.bbox.map(String) : ['', '', '', '']); setBlocked(false) }, [selected?.id, selected?.annotation])
  const reload = async (owner: string, epoch: number) => {
    if (!selected || !current(owner) || generation.current !== epoch) return
    setBlocked(true)
    let result: TrainingFrame
    try { result = await client.fetchQuery({ queryKey: ['vision-training-record', owner, selected?.id], queryFn: () => training.getFrame(selected!.id), staleTime: 0 }) } catch { if (current(owner) && generation.current === epoch) setError(t('vis.authoritative_reload_failed_reload_before_trying_to')); return }
    if (generation.current !== epoch || !current(owner)) return
    setSelection({ row: result, audience: owner }); setPreviewRevision(value => value + 1); setBlocked(false)
  }
  const save = async () => {
    if (pending.current !== null || blocked || !selected || !image || !current(audience) || !canDo('printers.edit')) return
    const negative = label === 'false_positive'; const bbox = negative ? [] : box.map(Number)
    if (!['spaghetti', 'first_layer', 'detachment', 'build_plate_empty', 'false_positive'].includes(label) || (!negative && (box.some(value => !value.trim()) || bbox.some(value => !Number.isFinite(value)) || !(0 <= bbox[0] && bbox[0] < bbox[2] && bbox[2] <= image.width && 0 <= bbox[1] && bbox[1] < bbox[3] && bbox[3] <= image.height)))) { setError(t('vis.choose_a_class_and_valid_image_coordinates')); return }
    const revision = selected.annotation?.revision ?? 0
    if (!Number.isInteger(revision) || revision < 0 || revision > 2147483646) { setError(t('vis.existing_annotation_revision_is_unsupported')); return }
    const attempt = { owner: audience, epoch: generation.current, id: selected.id, body: { expected_revision: revision, expected_image_sha256: image.digest, class: label, negative, bbox } }
    pending.current = attempt.epoch; setBusy(true); setError('')
    try {
      if (!current(attempt.owner)) return
      await training.annotate(attempt.id, attempt.body)
      if (generation.current !== attempt.epoch || !current(attempt.owner)) return
      client.invalidateQueries({ queryKey: ['vision-training', audience] }); client.invalidateQueries({ queryKey: ['vision-detections', audience] }); close()
    } catch {
      if (generation.current !== attempt.epoch || !current(attempt.owner)) return
      setError(t('vis.save_unconfirmed_reload_authoritative_state_and_preview')); setBlocked(true)
      try { await reload(attempt.owner, attempt.epoch) } catch { if (current(attempt.owner) && generation.current === attempt.epoch) setError(t('vis.authoritative_reload_failed_reload_before_trying_to')) }
    } finally { if (generation.current === attempt.epoch) { pending.current = null; setBusy(false) } }
  }
  const exportData = async () => {
    if (exportRequest.current || !current(audience)) return
    const controller = new AbortController(), owner = audience; exportRequest.current = controller; setExporting(true); setError('')
    let timedOut = false
    const timer = setTimeout(() => { timedOut = true; controller.abort(); if (current(owner)) setError(t('vis.export_timed_out_try_again')) }, 30_000); let url = ''
    try {
      const response = await fetch('/api/vision/training-data/export', { credentials: 'include', signal: controller.signal })
      if (response.headers.get('content-type')?.split(';')[0].trim().toLowerCase() !== 'application/zip') throw new Error(t('vis.expected_a_zip_dataset'))
      const bytes = await boundedBytes(response, 80 * MiB, controller)
      if (controller.signal.aborted || !current(owner)) return
      url = URL.createObjectURL(new Blob([bytes], { type: 'application/zip' }))
      if (!current(owner)) return
      const link = document.createElement('a'); link.href = url; link.download = 'vision-maintenance-dataset.zip'; link.click()
    } catch (err) { if ((!controller.signal.aborted || timedOut) && current(owner)) setError(timedOut ? t('vis.export_timed_out_try_again') : err instanceof Error ? requestMessage(err, t) : t('stock.export_failed')) }
    finally { clearTimeout(timer); controller.abort(); if (url) URL.revokeObjectURL(url); if (exportRequest.current === controller) { exportRequest.current = null; if (current(owner)) setExporting(false) } }
  }
  if (!audience) return <p>{t('vis.historical_vision_datasets_are_available_to_platform')}</p>
  const annotation = selected?.annotation
  const invalidAnnotation = !!annotation && (typeof annotation !== 'object' || !Number.isInteger(annotation.revision) || annotation.revision < 1 || annotation.revision > 2147483646 || typeof annotation.class !== 'string' || !['spaghetti', 'first_layer', 'detachment', 'build_plate_empty', 'false_positive'].includes(annotation.class) || typeof annotation.negative !== 'boolean' || annotation.negative !== (annotation.class === 'false_positive') || !Array.isArray(annotation.bbox) || (annotation.negative ? annotation.bbox.length !== 0 : annotation.bbox.length !== 4 || annotation.bbox.some(value => typeof value !== 'number' || !Number.isFinite(value))) || !/^[0-9a-f]{64}$/.test(annotation.image_sha256))
  const mismatch = !!(image && !invalidAnnotation && selected?.annotation && selected.annotation.image_sha256 !== image.digest)
  return <section className="space-y-3" aria-label={t('vis.historical_training_dataset')}>
    <p>{t('vis.historical_owner_unknown_platform_maintenance_annotations_only')}</p>
    <div className="flex gap-2"><Button onClick={() => setLayout('grid')} aria-pressed={layout === 'grid'}>{t('vis.dataset_grid')}</Button><Button onClick={() => setLayout('list')} aria-pressed={layout === 'list'}>{t('vis.dataset_list')}</Button>
      <select aria-label={t('vis.annotation_filter')} value={filter} onChange={event => { close(); setPage(0); setFilter(event.target.value) }}><option value="all">{t('vis.all_annotations')}</option><option value="labeled">{t('vis.annotated')}</option><option value="unlabeled">{t('vis.unannotated')}</option></select>
      <Button onClick={() => void exportData()} loading={exporting}>{t('vis.export_training_zip')}</Button></div>
    {direct.error && <p role="alert">{t('vis.selected_frame_metadata_unavailable_refresh_before_annotating')}</p>}{error && <p role="alert">{error}</p>}{query.isLoading && <p>{t('vis.loading_dataset')}</p>}{query.error && <p role="alert">{t('vis.dataset_unavailable')} <button onClick={() => query.refetch()}>{t('common.retry')}</button></p>}
    <div className={layout === 'grid' ? 'grid gap-3 sm:grid-cols-2 lg:grid-cols-3' : 'flex flex-col gap-3'}>{rows.map((row, index) => <article key={row.id} className="rounded border p-3">
      {layout === 'grid' && index < 4 && <BoundedVisionImage path={row.frame_path} audience={audience} alt={t('vis.training_thumbnail')} className="max-h-32" />}
      <p>{t('vis.record', { id: row.id, type: detectionCode(row.detection_type, t), annotation: row.annotation ? t('vis.annotation', { label: detectionCode(row.annotation.class, t) }) : t('vis.unannotated') })}</p><Button onClick={() => { if (current(audience)) { close(); setSelection({ row, audience }) } }}>{t('vis.preview_and_label')}</Button>
    </article>)}</div>
    {!query.isLoading && rows.length === 0 && <p>{t('vis.no_registered_detection_backed_frames_match_these')}</p>}
    <div className="flex gap-2"><Button disabled={page === 0} onClick={() => { close(); setPage(value => value - 1) }}>{t('vis.previous_dataset_page')}</Button><Button disabled={rows.length < 25} onClick={() => { close(); setPage(value => value + 1) }}>{t('vis.next_dataset_page')}</Button></div>
    <Modal isOpen={!!selected} onClose={close} title={t('vis.human_training_annotation')}><p>{t('vis.this_edits_the_maintenance_annotation_not_the')}</p>
      {selected && <BoundedVisionImage key={`${selected.id}:${previewRevision}`} path={selected.frame_path} audience={audience} selected alt={t('vis.annotation_preview')} className="max-h-80" onImage={setImage} />}
      {image && <p>{t('vis.coordinates', { width: image.width, height: image.height })}</p>}
      <select aria-label={t('vis.human_class')} value={label} disabled={busy || !canDo('printers.edit')} onChange={event => setLabel(event.target.value)}><option value="">{t('vis.choose_a_class')}</option>{['spaghetti', 'first_layer', 'detachment', 'build_plate_empty', 'false_positive'].map(value => <option key={value} value={value}>{detectionCode(value, t)}</option>)}</select>
      {label !== 'false_positive' && [t('labels.left'), t('labels.top'), t('labels.right'), t('vis.bottom')].map((name, index) => <label key={index}>{name}<input aria-label={name} type="number" step="any" value={box[index]} disabled={busy || !canDo('printers.edit')} onChange={event => setBox(values => values.map((value, i) => i === index ? event.target.value : value))} /></label>)}
      {invalidAnnotation && <p role="alert">{t('vis.existing_annotation_is_invalid_maintenance_repair_is')}</p>}{mismatch && <p role="alert">{t('vis.stored_annotation_refers_to_different_bytes_maintenance')}</p>}
      <Button onClick={() => void save()} loading={busy} disabled={!image || invalidAnnotation || mismatch || blocked || !canDo('printers.edit')}>{t('vis.save_human_annotation')}</Button>
      {blocked && <Button onClick={() => void reload(audience, generation.current)}>{t('vis.reload_authoritative_annotation')}</Button>}
    </Modal>
  </section>
}
