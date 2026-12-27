import { requestMessage } from '../../i18n/requestError'
import { useTranslation } from '../../contexts/I18nContext'
import AmsDrying from './AmsDrying'
import FeedingNotice, { FeedingLabel } from './FeedingNotice'
import PrinterGramReading from '../inventory/PrinterGramReading'
import PrinterNumber from '../ui/PrinterNumber'
import { useFoundry } from '../../hooks/themePreferences'
import SlotTile from '../foundry/SlotTile'
import { displayName } from '../../utils/displayName'
import { stageLabel } from '../../utils/printStage'
import { Thermometer, Wind, Activity } from 'lucide-react'
import { classicSlotAppearance, offlineLabel, slotFullName, nozzleLabel, isOnline, isActivePrintState, fanSpeedDisplay } from '../../utils/shared'
import { SpoolRing } from '../ui'
import PrintProgress from './PrintProgress'
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { filaments, printers, spools } from '../../api'
import { canDo } from '../../permissions'
import FilamentSlotEditor from './FilamentSlotEditor'
import { RunoutLabels } from './SlotLabel'
import InstalledNozzles from './InstalledNozzles'
import type { FilamentSlotUpdate, InstalledNozzle } from '../../types/printer'

// TODO: type this properly — runtime printer shape has extra MQTT fields
interface PrinterLike {
  installed_nozzles?: InstalledNozzle[] | null
  name: string
  nozzle_temp: number | null
  nozzle_target_temp: number | null
  bed_temp: number | null
  bed_target_temp: number | null
  fan_speed: number | null
  api_type?: string | null
  print_stage: string | null
  gcode_state: string | null
  mc_percent?: number
  mc_remaining_time?: number
  current_print_display_name?: string
  gcode_file?: string
  layer_num?: number
  total_layer_num?: number
  filament_slots?: any[]
  [key: string]: any
}

export function PrinterInfoPanel({ printer }: { printer: PrinterLike }) {
  const { t } = useTranslation()
  const online = isOnline(printer)
  const nozTemp = printer.nozzle_temp != null ? Math.round(printer.nozzle_temp) : null
  const nozTarget = printer.nozzle_target_temp != null ? Math.round(printer.nozzle_target_temp) : null
  const bedTemp = printer.bed_temp != null ? Math.round(printer.bed_temp) : null
  const bedTarget = printer.bed_target_temp != null ? Math.round(printer.bed_target_temp) : null
  const fan = fanSpeedDisplay(printer.api_type, printer.fan_speed)
  const stage = printer.print_stage && printer.print_stage !== 'Idle' ? printer.print_stage : null

  return (
    <div className="bg-[var(--brand-card-bg)] rounded-md border border-[var(--brand-card-border)] p-4">
      <h3 className="text-sm font-medium text-[var(--brand-text-secondary)] mb-3">{t('detail.status')}</h3>
      <div className="space-y-3">
        <div className="flex items-center justify-between">
          <span className="text-sm text-[var(--brand-text-secondary)]">{t('common.status')}</span>
          <div className="flex items-center gap-2">
            <div className={`w-2 h-2 rounded-full ${online ? 'bg-green-500' : 'bg-[var(--brand-text-muted)]'}`} />
            <span className={`text-sm ${online ? 'text-green-400' : 'text-[var(--brand-text-muted)]'}`}>{online ? t('printers.online') : offlineLabel(printer.connection_issue, t)}</span>
          </div>
        </div>
        {stage && (
          <div className="flex items-center justify-between">
            <span className="text-sm text-[var(--brand-text-secondary)]">{t('detail.stage')}</span>
            <span className="text-sm text-[var(--brand-primary)]">{stageLabel(stage, t)}</span>
          </div>
        )}
        {nozTemp != null && (
          <div className="flex items-center justify-between">
            <span className="text-sm text-[var(--brand-text-secondary)] flex items-center gap-1.5"><Thermometer size={13} /> {t('printers.nozzle_temp')}</span>
            <PrinterNumber as="span" className={`text-sm ${nozTarget && nozTarget > 0 ? 'text-orange-400' : 'text-[var(--brand-text-secondary)]'}`}>
              {nozTemp}°{nozTarget && nozTarget > 0 ? `/${nozTarget}°C` : 'C'}
            </PrinterNumber>
          </div>
        )}
        {bedTemp != null && (
          <div className="flex items-center justify-between">
            <span className="text-sm text-[var(--brand-text-secondary)] flex items-center gap-1.5"><Thermometer size={13} /> {t('printers.bed_temp')}</span>
            <PrinterNumber as="span" className={`text-sm ${bedTarget && bedTarget > 0 ? 'text-orange-400' : 'text-[var(--brand-text-secondary)]'}`}>
              {bedTemp}°{bedTarget && bedTarget > 0 ? `/${bedTarget}°C` : 'C'}
            </PrinterNumber>
          </div>
        )}
        {fan != null && (
          <div className="flex items-center justify-between">
            <span className="text-sm text-[var(--brand-text-secondary)] flex items-center gap-1.5"><Wind size={13} /> {t('detail.fan')}</span>
            <PrinterNumber as="span" className="text-sm text-[var(--brand-text-secondary)]">{fan.text}</PrinterNumber>
          </div>
        )}
      </div>
    </div>
  )
}

function RackSlotEditors({ printer }: { printer: PrinterLike }) {
  const { t } = useTranslation()
  const queryClient = useQueryClient()
  const editable = canDo('printers.slots')
  const materials = useQuery({ queryKey: ['filaments-combined'], queryFn: () => filaments.combined(), enabled: editable })
  const inventory = useQuery({ queryKey: ['spools'], queryFn: () => spools.list({ status: 'active' }), enabled: editable })
  const refresh = () => {
    queryClient.invalidateQueries({ queryKey: ['printer', String(printer.id)] })
    queryClient.invalidateQueries({ queryKey: ['printers'] })
  }
  const save = useMutation({
    mutationFn: ({ position, data }: { position: number; data: FilamentSlotUpdate }) => printers.updateSlot(printer.id, position, data),
    onSuccess: refresh,
  })
  return <section aria-label={t('slot.filament')} className="mb-6">
    <h2 className="font-medium">{t('slot.odin')}</h2>
    {save.isError && <p role="alert">{requestMessage(save.error, t)}</p>}
    <InstalledNozzles rack humidity={printer.ams_humidity} nozzles={printer.installed_nozzles} slots={printer.filament_slots}
      feedingSlot={isActivePrintState(printer) ? printer.feeding_slot : null}
      renderSlot={slot => <FilamentSlotEditor printerId={printer.id} apiType={printer.api_type} slot={slot} rack
        allFilaments={materials.data} spools={inventory.data}
        onSave={data => Object.keys(data).length ? save.mutate({ position: slot.slot_number, data: data as FilamentSlotUpdate }) : refresh()} />} />
  </section>
}

export function FilamentSlotsPanel({ printer, rackDetail = false }: { printer: PrinterLike; rackDetail?: boolean }) {
  const { t } = useTranslation()
  const foundry = useFoundry()
  const slots = printer.filament_slots || []
  const drying = <AmsDrying t={t} units={printer.ams_drying} />
  const notice = <FeedingNotice printer={printer} />
  if (rackDetail) {
    if (printer.filament_source !== 'filament-ledger') return <>{drying}<RackSlotEditors printer={printer} />{notice}</>
    return <>{drying}<InstalledNozzles rack humidity={printer.ams_humidity} slots={slots} nozzles={printer.installed_nozzles}
      feedingSlot={isActivePrintState(printer) ? printer.feeding_slot : null}
      renderSlot={slot => <SlotTile slot={slot} label={t('slot.position', { number: slot.slot_number })} />} />{notice}</>
  }
  if (!slots.length) return drying
  if (foundry) return <>{drying}<section aria-label={t('slot.filament')} className="f-slots">{slots.map(slot => <SlotTile key={slot.slot_number} slot={slot} apiType={printer.api_type}
    state={printer.feeding_slot === slot.slot_number ? 'feeding' : undefined} />)}</section>{notice}</>

  return (
    <div className="bg-[var(--brand-card-bg)] rounded-md border border-[var(--brand-card-border)] p-4">
      <h3 className="text-sm font-medium text-[var(--brand-text-secondary)] mb-3">{t('slot.filament')}</h3>
      {drying}
      <div className="space-y-2">
        {slots.map((slot: any, idx: number) => {
          const appearance = classicSlotAppearance(slot)
          const name = slotFullName(slot, appearance.empty ? t('slot.empty') : t('slot.material'))
          return (
          <div key={idx} className="flex flex-wrap items-center gap-3">
            {slot.device_status === 'runout' ? (
              <div className="flex flex-1 min-w-0 flex-col gap-1"><RunoutLabels slot={slot} /></div>
            ) : <>
            <SpoolRing color={appearance.color} material={slot.material_type || slot.type} level={slot.remaining ?? null} empty={appearance.empty} size={20} />
            <span title={name} className="text-sm text-[var(--brand-text-secondary)] flex-1 min-w-0 break-words">{name}</span>
            {printer.feeding_state === 'ams_slot' && printer.feeding_slot === slot.slot_number && <FeedingLabel />}
            {slot.reported_by_printer === false && <span className="basis-full text-xs">{t('slot.name', { number: slot.slot_number })} · {t('slot.missing')}</span>}
            {slot.nozzle && <span className="text-xs">{nozzleLabel(slot.nozzle, t)}</span>}
            {slot.printer_reading && slot.remaining_weight == null && <span className="text-xs">{t('slot.balance_unknown')}</span>}
            {!slot.printer_reading && slot.remaining == null && <span className="text-xs text-[var(--brand-text-muted)]">{slot.assigned_spool_id != null && slot.remaining_weight == null ? t('slot.not_measured') : t('slot.remaining_unknown')}</span>}
            {slot.spool_change_pending && <a href="/printers" className="text-xs text-amber-400">{t('slot.confirm_change')}</a>}
            {slot.remaining_weight != null && (
              <PrinterNumber as="span" className={`text-xs ${slot.remaining_weight < 100 ? 'text-amber-400' : 'text-[var(--brand-text-muted)]'}`}>
                {slot.printer_reading ? t('slot.balance', { amount: `${Math.round(slot.remaining_weight)}g` }) : `${Math.round(slot.remaining_weight)}g`}
              </PrinterNumber>
            )}
            {slot.printer_reading && <div className="basis-full"><PrinterGramReading reading={slot.printer_reading} balance={slot.remaining_weight} /></div>}
            </>}
          </div>
        )})}
      </div>
      {notice}
    </div>
  )
}

export function ActiveJobPanel({ printer }: { printer: PrinterLike }) {
  const { t } = useTranslation()
  const isPrinting = isOnline(printer) && isActivePrintState(printer)
  if (!isPrinting) return null

  const jobName = displayName({ display_name: printer.current_print_display_name, filename: printer.gcode_file }, t('common.unnamed_print'))
  const currentLayer = printer.layer_num
  const totalLayers = printer.total_layer_num

  return (
    <div className="bg-[var(--brand-card-bg)] rounded-md border border-[var(--brand-card-border)] p-4">
      <h3 className="text-sm font-medium text-[var(--brand-text-secondary)] mb-3 flex items-center gap-1.5">
        <Activity size={13} className="text-[var(--brand-primary)] animate-pulse" /> {t('detail.current')}
      </h3>
      <p className="text-sm font-medium mb-3 truncate">{jobName}</p>
      <PrintProgress percent={printer.mc_percent} remainingMinutes={printer.mc_remaining_time} />
      {currentLayer && totalLayers && (
        <p className="text-xs text-[var(--brand-text-muted)]">{t('live.layer', { current: currentLayer, total: totalLayers, age: '' })}</p>
      )}
    </div>
  )
}
