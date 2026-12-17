import { requestMessage } from '../../i18n/requestError'
import { useTranslation } from '../../contexts/I18nContext'
import ReadTags, { type TagPrinter } from './ReadTags'
import { materialLabel } from '../../utils/shared'
import { useEffect, useState } from 'react'
import { fetchAPI } from '../../api/client'
import { canDo } from '../../permissions'

type Preset = { preset_id: string; material: string; nozzle_temp_min: number; nozzle_temp_max: number }

export default function TraySettings({ printerId, rack = false, printer }: { printerId: number; rack?: boolean; printer?: TagPrinter }) {
  const { t } = useTranslation()
  const [presets, setPresets] = useState<Preset[]>([])
  const [open, setOpen] = useState(false)
  const [pending, setPending] = useState(false)
  const [message, setMessage] = useState<string | null>('')
  const [preset, setPreset] = useState({ preset_id: '', material: '', nozzle_temp_min: '', nozzle_temp_max: '' })
  const [ams, setAms] = useState('0')
  const [slot, setSlot] = useState(rack ? '1' : '0')
  const [color, setColor] = useState('#FFFFFF')
  useEffect(() => {
    let current = true
    if (open) fetchAPI<Preset[]>(`/printers/${printerId}/ams/presets`).then(value => {
      if (current) setPresets(value)
    }).catch(() => { if (current) setMessage(null) })
    return () => { current = false }
  }, [open, printerId])
  if (!canDo('printers.edit')) return null
  const labels = { preset_id: t('tray.id'), material: t('spools.material'), nozzle_temp_min: t('tray.min'), nozzle_temp_max: t('tray.max') }
  return <div className="my-3 text-sm">
    {!rack && printer && <ReadTags printer={printer} single />}
    <button type="button" onClick={() => setOpen(!open)}>{t('tray.configure')}</button>
    {open && <form className="space-y-2 mt-2 [&_select]:max-w-full [&_input]:max-w-full" onSubmit={async event => {
      event.preventDefault()
      if (pending || !canDo('printers.edit')) return
      setPending(true); setMessage('')
      try {
        const reply = await fetchAPI<{ result: string; reason: string | null }>(`/printers/${printerId}/ams/${rack ? 32 : ams}/slots/${rack ? Number(slot) - 1 : slot}`, {
          method: 'PUT', body: JSON.stringify({ ...preset, color, nozzle_temp_min: Number(preset.nozzle_temp_min), nozzle_temp_max: Number(preset.nozzle_temp_max) }),
        })
        setMessage(reply.reason ? t('tray.reason', { result: reply.result, reason: reply.reason }) : t('tray.result', { result: reply.result }))
      } catch (error: any) {
        setMessage(error.detail?.reason != null
          ? t('tray.reason', { result: error.detail.result ?? t('tray.unknown'), reason: error.detail.reason })
          : requestMessage(error, t) || t('tray.failed'))
      }
      finally { setPending(false) }
    }}>
      <p>{t('tray.instruction')}</p>
      {presets.length > 0 && <label className="block">{t('tray.preset')}<select aria-label={t('tray.preset')} defaultValue="" onChange={event => {
        const selected = presets[Number(event.target.value)]
        if (selected) setPreset({ ...selected, nozzle_temp_min: String(selected.nozzle_temp_min), nozzle_temp_max: String(selected.nozzle_temp_max) })
      }}><option value="" disabled>{t('tray.select')}</option>{presets.map((item, index) => <option key={index} value={index}>{item.preset_id} · {materialLabel(item.material)} · {item.nozzle_temp_min}–{item.nozzle_temp_max} C</option>)}</select></label>}
      {!rack && <label className="block">AMS (0–3)<input aria-label="AMS" type="number" min="0" max="3" required value={ams} onChange={event => setAms(event.target.value)} /></label>}
      <label className="block">{rack ? t('tray.position_range') : t('tray.slot_range')}<input aria-label={rack ? t('tray.position') : t('tray.slot')} type="number" min={rack ? 1 : 0} max={rack ? 9 : 3} required value={slot} onChange={event => setSlot(event.target.value)} /></label>
      {(['preset_id', 'material', 'nozzle_temp_min', 'nozzle_temp_max'] as const).map(key => <label className="block" key={key}>
        {labels[key]}
        <input required aria-label={t.locale === 'en' ? key : labels[key]} type={key.startsWith('nozzle') ? 'number' : 'text'} min="0" max="350" value={preset[key]} onChange={event => setPreset({ ...preset, [key]: event.target.value })} />
      </label>)}
      <label className="block">{t('tray.colour')}<input aria-label={t('tray.colour')} type="color" value={color} onChange={event => setColor(event.target.value)} /></label>
      <button disabled={pending} type="submit">{pending ? t('tray.wait') : t('tray.set')}</button>
    </form>}
    {message !== '' && <p role="status">{message ?? t('tray.unavailable')}</p>}
  </div>
}
