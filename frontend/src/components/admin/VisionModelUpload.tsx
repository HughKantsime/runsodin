import { useTranslation } from '../../contexts/I18nContext'
import { useRef, useState } from 'react'
import { vision } from '../../api'

export default function VisionModelUpload({ onUploaded }) {
  const { t } = useTranslation()
  const file = useRef<HTMLInputElement>(null)
  const inFlight = useRef(false)
  const [format, setFormat] = useState('obico_boxes_confs')
  const [kind, setKind] = useState('spaghetti')
  const [layout, setLayout] = useState('channels_first')
  const [size, setSize] = useState(416)
  const [classes, setClasses] = useState(1)
  const [positive, setPositive] = useState('0')
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState('')
  const upload = async () => {
    if (inFlight.current) return
    const selected = file.current?.files?.[0]
    if (!selected) { setError(t('vis.choose_an_onnx_file_first')); return }
    const parts = positive.split(',').map(x => x.trim())
    const ids = parts.map(Number)
    if (!Number.isInteger(size) || size < 16 || size > 4096 || !Number.isInteger(classes)
      || classes < 1 || classes > 1000 || parts.some(x => !x)
      || ids.some(x => !Number.isInteger(x) || x < 0 || x >= classes) || new Set(ids).size !== ids.length) {
      setError(t('vis.check_input_size_class_count_and_positive')); return
    }
    const contract = { version: 1, format, layout: format === 'obico_boxes_confs' ? null : layout,
      class_count: format === 'obico_boxes_confs' ? 1 : classes,
      positive_class_ids: format === 'obico_boxes_confs' ? [0] : ids }
    inFlight.current = true
    setBusy(true); setError('')
    try {
      try {
        await vision.uploadModel(selected, selected.name.replace(/\.onnx$/i, ''), kind, size, contract)
      } catch (failure) {
        if (failure?.status === 503) {
          try { await onUploaded() } catch { /* Keep uncertainty visible. */ }
          setError(t('vis.model_registration_is_unconfirmed_check_the_model'))
        } else setError(t('vis.model_upload_failed_check_its_output_contract'))
        return
      }
      if (file.current) file.current.value = ''
      try { await onUploaded() }
      catch { setError(t('vis.model_uploaded_but_the_registry_could_not')) }
    } finally { inFlight.current = false; setBusy(false) }
  }
  return <div className="space-y-3 text-sm">
    <label className="block">{t('vis.onnx_file')}<input className="block" ref={file} type="file" accept=".onnx" /></label>
    <div className="grid grid-cols-1 sm:grid-cols-2 gap-3">
      <label>{t('vis.detection_type')}<select className="block w-full bg-[var(--brand-input-bg)]" value={kind} onChange={e => setKind(e.target.value)}>
        <option value="spaghetti">{t('vis.spaghetti')}</option><option value="first_layer">{t('vis.first_layer_label')}</option>
        <option value="detachment">{t('vis.detachment')}</option><option value="build_plate_empty">{t('vis.empty_build_plate')}</option>
      </select></label>
      <label>{t('vis.output_format')}<select className="block w-full bg-[var(--brand-input-bg)]" value={format} onChange={e => { setFormat(e.target.value); setSize(e.target.value === 'obico_boxes_confs' ? 416 : 640) }}>
        <option value="obico_boxes_confs">{t('vis.obico_boxes_and_confidences')}</option><option value="yolov8_class_scores">{t('vis.yolov8_class_scores')}</option>
      </select></label>
      <label>{t('vis.image_input_size')}<input className="block w-full bg-[var(--brand-input-bg)]" type="number" min="16" max="4096" value={size} onChange={e => setSize(Number(e.target.value))} /></label>
      {format === 'yolov8_class_scores' && <>
        <label>{t('vis.output_layout')}<select className="block w-full bg-[var(--brand-input-bg)]" value={layout} onChange={e => setLayout(e.target.value)}>
          <option value="channels_first">{t('vis.features_then_boxes')}</option><option value="rows_first">{t('vis.boxes_then_features')}</option>
        </select></label>
        <label>{t('vis.class_count')}<input className="block w-full bg-[var(--brand-input-bg)]" type="number" min="1" max="1000" value={classes} onChange={e => setClasses(Number(e.target.value))} /></label>
        <label>{t('vis.positive_class_ids')}<input className="block w-full bg-[var(--brand-input-bg)]" value={positive} onChange={e => setPositive(e.target.value)} /></label>
        <p className="sm:col-span-2 text-xs text-[var(--brand-text-muted)]">{t('vis.use_the_model_export_s_layout_and')}</p>
      </>}
    </div>
    {error && <p role="alert" className="text-red-400">{error}</p>}
    <button onClick={upload} disabled={busy} className="px-3 py-2 rounded-md bg-[var(--brand-input-bg)] disabled:opacity-50">{busy ? t('upload.uploading') : t('vis.upload_model')}</button>
  </div>
}
