import { useTranslation } from '../../contexts/I18nContext'
import { useClassicMode } from '../../hooks/themePreferences'
import { detectionCode, modelReadiness } from '../vision/visionLabels'
import { useState, useEffect } from 'react'
import { Save, Eye, CheckCircle } from 'lucide-react'
import clsx from 'clsx'
import { vision, printers, type VisionMonitorStatus } from '../../api'
import ModelUpload from './VisionModelUpload'
import VisionTrainingCrop from './VisionTrainingCrop'
import { getCurrentUser } from '../../permissions'

export default function VisionSettingsTab() {
  const { t } = useTranslation()
  const classicMode = useClassicMode()
  const [globalSettings, setGlobalSettings] = useState<{ enabled: boolean; retention_days: number; max_threads?: number }>({ enabled: true, retention_days: 30 })
  const [monitorStatus, setMonitorStatus] = useState<VisionMonitorStatus | null>(null)
  const [printerSettings, setPrinterSettings] = useState([])
  const [models, setModels] = useState([])
  const [saving, setSaving] = useState(false)
  const [msg, setMsg] = useState('')
  const user = getCurrentUser()
  const managesGlobalModels = user?.role === 'admin' && !user.group_id

  useEffect(() => {
    // Load global settings
    vision.getSettings().then(s => setGlobalSettings(prev => ({ ...prev, ...s }))).catch(() => {})
    vision.monitorStatus?.()?.then(setMonitorStatus).catch(() => {})
    // Load models
    if (managesGlobalModels) vision.getModels().then(setModels).catch(() => setMsg(t('vis.model_registry_could_not_be_loaded')))
    // Load printers with vision settings
    printers.list().then(async (printerList) => {
      // Same effective-camera rule as the monitor: a stored URL, or one derived from the
      // printer's credentials (auto-configured Bambu X1C/X1E/H2D), reported by the server.
      let sources = new Map()
      try {
        sources = new Map((await vision.cameraPrinters()).map(item => [item.printer_id, item.camera_source]))
      } catch { /* older server or no access: stored camera URLs only */ }
      const withVision = await Promise.all(
        printerList.filter(p => p.camera_url || sources.has(p.id)).map(async (p) => {
          try {
            const vs = await vision.getPrinterSettings(p.id)
            return { ...p, vision: vs, camera_source: sources.get(p.id) }
          } catch { return { ...p, vision: null, camera_source: sources.get(p.id) } }
        })
      )
      setPrinterSettings(withVision)
    }).catch(() => {})
  }, [])

  const saveGlobal = async () => {
    setSaving(true)
    try {
      await vision.updateSettings(globalSettings)
      setMsg(t('vis.settings_saved'))
      setTimeout(() => setMsg(''), 2000)
    } catch { setMsg(t('library.save_failed')) }
    setSaving(false)
  }

  const savePrinterVision = async (printerId, data) => {
    try {
      await vision.updatePrinterSettings(printerId, data)
      setPrinterSettings(prev => prev.map(p =>
        p.id === printerId ? { ...p, vision: { ...p.vision, ...data } } : p
      ))
    } catch (e) { console.error('Failed to save printer vision settings:', e) }
  }

  // Throws on failure so the crop panel can show it.
  const saveTrainingCrop = async (printerId, crop) => {
    await vision.updatePrinterSettings(printerId, { training_crop: crop })
    setPrinterSettings(prev => prev.map(p =>
      p.id === printerId ? { ...p, vision: { ...p.vision, training_crop: crop } } : p
    ))
  }

  const activateModel = async (modelId) => {
    try {
      await vision.activateModel(modelId)
      setModels(await vision.getModels())
    } catch { setMsg(t('vis.model_activation_failed')) }
  }

  return (
    <div className="max-w-4xl space-y-6">
      {/* Global Settings */}
      <div className="bg-[var(--brand-card-bg)] rounded-md border border-[var(--brand-card-border)] p-4 md:p-6">
        <div className="flex items-center gap-2 mb-4">
          <Eye size={18} className="text-purple-400" />
          <h2 className="text-lg font-display font-semibold">Vigil AI</h2>
        </div>
        <p className="text-sm text-[var(--brand-text-secondary)] mb-4">
          {t('vis.ai_powered_print_failure_detection_using_local')}
        </p>

        <div className="space-y-4">
          <label className="flex items-center gap-3">
            <input
              type="checkbox"
              checked={globalSettings.enabled}
              onChange={e => setGlobalSettings(s => ({ ...s, enabled: e.target.checked }))}
              className="rounded-md"
            />
            <span className="text-sm">{t('vis.enable_vigil_ai_globally')}</span>
          </label>

          <div className="flex items-center gap-3">
            <label className="text-sm text-[var(--brand-text-secondary)]">{t('vis.frame_retention')}</label>
            <input aria-label={t('vis.frame_retention_days')}
              type="range" min="7" max="90" step="1"
              value={globalSettings.retention_days}
              onChange={e => setGlobalSettings(s => ({ ...s, retention_days: parseInt(e.target.value) }))}
              className="flex-1 max-w-xs"
            />
            <span className="text-sm w-16">{t('service.count_days', { count: globalSettings.retention_days })}</span>
          </div>

          <div className="flex items-center gap-3">
            <label htmlFor="vision-max-threads" className="text-sm text-[var(--brand-text-secondary)]">{t('vis.max_printers_monitored_at_once')}</label>
            <input
              id="vision-max-threads" type="number" min="1" max="256" step="1"
              value={globalSettings.max_threads ?? monitorStatus?.max_threads ?? 16}
              onChange={e => setGlobalSettings(s => ({ ...s, max_threads: parseInt(e.target.value) }))}
              className="w-20 bg-[var(--brand-input-bg)] border border-[var(--brand-card-border)] rounded-md px-2 py-1 text-sm"
            />
          </div>
          {monitorStatus?.capped && (
            <p role="alert" className="text-sm text-yellow-300">
              {t('vis.cap', {
                active: monitorStatus.active_threads ?? monitorStatus.max_threads, max: monitorStatus.max_threads,
                count: monitorStatus.capped_count,
                ids: monitorStatus.capped_printer_ids.length ? t('vis.ids', { ids: monitorStatus.capped_printer_ids.join(', ') }) : '',
              })}
            </p>
          )}

          {typeof monitorStatus?.detection_ms === 'number' && (
            <p className="text-sm text-[var(--brand-text-muted)]">
              {t('vis.detection_time', { ms: monitorStatus.detection_ms })}
            </p>
          )}

          <div className="flex items-center gap-2">
            <button onClick={saveGlobal} disabled={saving} className={clsx(
              'px-4 py-2 bg-[var(--brand-primary)] hover:bg-[var(--brand-primary)] rounded-md text-sm font-medium transition-colors disabled:opacity-50',
              classicMode && 'text-[var(--brand-on-primary)]',
            )}>
              <Save size={14} className="inline mr-1.5" />
              {t('common.save')}
            </button>
            {msg && <span className="text-sm text-green-400">{msg}</span>}
          </div>
        </div>
      </div>

      {/* Per-Printer Settings */}
      <div className="bg-[var(--brand-card-bg)] rounded-md border border-[var(--brand-card-border)] p-4 md:p-6">
        <h3 className="text-base font-semibold mb-3">{t('vis.per_printer_detection_settings')}</h3>
        {printerSettings.length === 0 && (
          <p className="text-sm text-[var(--brand-text-muted)]">{t('cameraView.no_printers_with_cameras_configured')}</p>
        )}
        <div className="space-y-3">
          {printerSettings.map(p => {
            const vs = p.vision || {}
            return (
              <div key={p.id} className="bg-[var(--brand-input-bg)] rounded-md p-3">
                <div className="flex items-center justify-between mb-2">
                  <span className="font-medium text-sm">
                    {p.nickname || p.name}
                    {p.camera_source === 'auto' && <span className="ml-2 text-xs font-normal text-[var(--brand-text-muted)]">{t('vis.built_in_camera_auto')}</span>}
                  </span>
                  <label className="flex items-center gap-2 text-xs">
                    <input
                      type="checkbox"
                      checked={vs.enabled !== 0}
                      onChange={e => savePrinterVision(p.id, { enabled: e.target.checked ? 1 : 0 })}
                    />
                    {t('cameraView.enabled')}
                  </label>
                </div>
                {monitorStatus?.frozen_printer_ids?.includes(p.id) && (
                  <p role="alert" className={clsx('mb-2 text-sm', classicMode === 'light' ? 'text-amber-700' : 'text-amber-400')}>
                    {t('vis.camera_frozen')}
                  </p>
                )}
                {monitorStatus?.slow_printer_ids?.includes(p.id) && (
                  <p role="alert" className={clsx('mb-2 text-sm', classicMode === 'light' ? 'text-amber-700' : 'text-amber-400')}>
                    {t('vis.slow_detection')}
                  </p>
                )}
                {vs.enabled !== 0 && (
                  <div className="grid grid-cols-2 md:grid-cols-4 gap-3 text-xs">
                    {/* Spaghetti */}
                    <div>
                      <label className="flex items-center gap-1.5 mb-1">
                        <input type="checkbox" checked={vs.spaghetti_enabled !== 0}
                          onChange={e => savePrinterVision(p.id, { spaghetti_enabled: e.target.checked ? 1 : 0 })}
                        />
                        <span className={classicMode === 'dark' ? 'text-red-300' : 'text-red-400'}>{t('vis.spaghetti')}</span>
                      </label>
                      <input aria-label={t('vis.spaghetti_detection_threshold')} type="range" min="0.3" max="0.95" step="0.05"
                        value={vs.spaghetti_threshold || 0.65}
                        onChange={e => savePrinterVision(p.id, { spaghetti_threshold: parseFloat(e.target.value) })}
                        className="w-full"
                      />
                      <span className="text-[var(--brand-text-muted)]">{((vs.spaghetti_threshold || 0.65) * 100).toFixed(0)}%</span>
                    </div>

                    {/* First Layer */}
                    <div>
                      <label className="flex items-center gap-1.5 mb-1">
                        <input type="checkbox" checked={vs.first_layer_enabled !== 0}
                          onChange={e => savePrinterVision(p.id, { first_layer_enabled: e.target.checked ? 1 : 0 })}
                        />
                        <span className={classicMode === 'light' ? 'text-amber-700' : 'text-amber-400'}>{t('vis.first_layer')}</span>
                      </label>
                      <input aria-label={t('vis.first_layer_detection_threshold')} type="range" min="0.3" max="0.95" step="0.05"
                        value={vs.first_layer_threshold || 0.60}
                        onChange={e => savePrinterVision(p.id, { first_layer_threshold: parseFloat(e.target.value) })}
                        className="w-full"
                      />
                      <span className="text-[var(--brand-text-muted)]">{((vs.first_layer_threshold || 0.60) * 100).toFixed(0)}%</span>
                    </div>

                    {/* Detachment */}
                    <div>
                      <label className="flex items-center gap-1.5 mb-1">
                        <input type="checkbox" checked={vs.detachment_enabled !== 0}
                          onChange={e => savePrinterVision(p.id, { detachment_enabled: e.target.checked ? 1 : 0 })}
                        />
                        <span className={classicMode === 'light' ? 'text-orange-700' : 'text-orange-400'}>{t('vis.detachment')}</span>
                      </label>
                      <input aria-label={t('vis.detachment_detection_threshold')} type="range" min="0.3" max="0.95" step="0.05"
                        value={vs.detachment_threshold || 0.70}
                        onChange={e => savePrinterVision(p.id, { detachment_threshold: parseFloat(e.target.value) })}
                        className="w-full"
                      />
                      <span className="text-[var(--brand-text-muted)]">{((vs.detachment_threshold || 0.70) * 100).toFixed(0)}%</span>
                    </div>

                    {/* Options */}
                    <div className="space-y-1.5">
                      <label className="flex items-center gap-1.5">
                        <input type="checkbox" className="size-6" checked={vs.auto_pause === 1}
                          onChange={e => savePrinterVision(p.id, { auto_pause: e.target.checked ? 1 : 0 })}
                        />
                        {t('vis.auto_pause')}
                      </label>
                      <label className="flex items-center gap-1.5">
                        <input type="checkbox" className="size-6" checked={vs.collect_training_data === 1}
                          onChange={e => savePrinterVision(p.id, { collect_training_data: e.target.checked ? 1 : 0 })}
                        />
                        {t('vis.collect_data')}
                      </label>
                      <div className="flex items-center gap-1">
                        <span className="text-[var(--brand-text-muted)]">{t('vis.interval')}</span>
                        <select
                          aria-label={t('vis.interval_label', { name: p.nickname || p.name })}
                          value={vs.capture_interval_sec || 10}
                          onChange={e => savePrinterVision(p.id, { capture_interval_sec: parseInt(e.target.value) })}
                          className="bg-[var(--brand-input-bg)] border border-[var(--brand-card-border)] rounded-md px-1 py-0.5 text-xs"
                        >
                          <option value={5}>{t('vis.seconds', { seconds: 5 })}</option>
                          <option value={10}>{t('vis.seconds', { seconds: 10 })}</option>
                          <option value={15}>{t('vis.seconds', { seconds: 15 })}</option>
                          <option value={30}>{t('vis.seconds', { seconds: 30 })}</option>
                          <option value={60}>{t('vis.seconds', { seconds: 60 })}</option>
                        </select>
                      </div>
                    </div>
                    {vs.collect_training_data === 1 && (
                      <div className="col-span-2 md:col-span-4">
                        <VisionTrainingCrop
                          name={p.nickname || p.name}
                          crop={vs.training_crop}
                          onSave={crop => saveTrainingCrop(p.id, crop)}
                        />
                      </div>
                    )}
                  </div>
                )}
              </div>
            )
          })}
        </div>
      </div>

      {/* Model Management */}
      {managesGlobalModels && <div className="bg-[var(--brand-card-bg)] rounded-md border border-[var(--brand-card-border)] p-4 md:p-6">
        <h3 className="text-base font-semibold mb-3">{t('vis.onnx_models')}</h3>
        <button className="text-sm mb-3 underline" onClick={async () => {
          try { setModels(await vision.getModels()) } catch { setMsg(t('vis.model_status_could_not_be_refreshed')) }
        }}>{t('vis.refresh_model_status')}</button>
        {models.length === 0 && (
          <p className="text-sm text-[var(--brand-text-muted)]">{t('vis.no_models_uploaded_upload_onnx_models_to')}</p>
        )}
        <div className="space-y-2">
          {models.map(m => (
            <div key={m.id} className="flex items-center justify-between py-2 px-3 bg-[var(--brand-input-bg)] rounded-md">
              <div className="flex items-center gap-3">
                <span className="text-sm font-medium">{m.name}</span>
                <span className="text-xs text-[var(--brand-text-muted)]">{detectionCode(m.detection_type, t)}</span>
                {m.version && <span className="text-xs text-[var(--brand-text-muted)]">v{m.version}</span>}
              </div>
              <div className="flex items-center gap-2">
                {m.is_active ? (
                  <span className="flex items-center gap-1 text-xs text-green-400">
                    <CheckCircle size={12} />
                    {t('vis.active')}
                    <span className="text-[var(--brand-text-muted)]">{t('vis.reported_readiness')} {modelReadiness(m.runtime_status?.state, t)}</span>
                  </span>
                ) : (
                  <button
                    onClick={() => activateModel(m.id)}
                    className="text-xs text-[var(--brand-text-secondary)] hover:text-white px-2 py-1 bg-[var(--brand-input-bg)] rounded-md transition-colors"
                  >
                    {t('vis.activate')}
                  </button>
                )}
              </div>
            </div>
          ))}
        </div>

        {/* Upload */}
        <div className="mt-3">
          <ModelUpload onUploaded={async () => setModels(await vision.getModels())} />
        </div>
      </div>}
    </div>
  )
}
