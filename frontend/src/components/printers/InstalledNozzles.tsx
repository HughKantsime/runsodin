import { useTranslation } from '../../contexts/I18nContext'
import { nozzleType } from './printerLabels'
import type { ReactNode } from 'react'
import SlotLabel from './SlotLabel'
import PrinterNumber from '../ui/PrinterNumber'
import type { FilamentSlot, InstalledNozzle, Printer } from '../../types/printer'
import { materialLabel, parseServerDate } from '../../utils/shared'

export function RackFilamentReading({ slot, rawId }: { slot?: FilamentSlot; rawId?: number }) {
  const { t } = useTranslation()
  const reading = slot?.rack_filament?.id === rawId ? slot?.rack_filament : null
  const reported = reading && [reading.type, reading.preset,
    reading.color && reading.color !== '00000000' && `#${reading.color.slice(0, 6)}`].filter(Boolean).join(', ')
  return reported ? <div>{reading?.source === 'printer' ? t('rack.report', { reading: reported }) : reading?.source == null ? t('rack.manual', { reading: reported }) : reading.source} <small>ID {rawId}</small></div> : null
}

export default function InstalledNozzles({ nozzles, rack = false, slots, renderSlot, feedingSlot, humidity }: {
  nozzles?: InstalledNozzle[] | null
  slots?: FilamentSlot[]
  feedingSlot?: number | null
  humidity?: Printer['ams_humidity']
  renderSlot?: (slot: FilamentSlot) => ReactNode
  rack?: boolean
}) {
  const { t, formatLocale } = useTranslation()
  const rackToolNames: Record<string, string> = { HS01: t('rack.standard'), HT01: 'TPU 2.85 mm' }
  const sides: Record<string, string> = { left: t('rack.left'), right: t('rack.right'), single: t('rack.single') }
  const [before, after] = t('rack.last').split('{time}')
  if (rack) {
    const tools = new Map(nozzles?.filter(n => n.side === 'rack' && n.position != null).map(n => [n.position!, n]))
    const inventory = new Map(slots?.map(slot => [slot.slot_number, slot]))
    const positions = [...new Set([...tools.keys(), ...inventory.keys()])].sort((a, b) => a - b)
    return <section aria-label={t('rack.title')} className="rounded-lg border border-[var(--brand-card-border)] p-3">
      <h2 className="font-medium">{t('rack.title')}</h2>
      {humidity && <p className="text-sm">
        {humidity.level == null ? t('ams.humidity') : t('rack.level', { level: humidity.level })}
        {humidity.percent != null && ` · ${humidity.percent}%`}
      </p>}
      {!tools.size && <p>{t('rack.none')}</p>}
      <ul className="mt-2 grid gap-1 text-sm sm:grid-cols-2">
        {positions.map(position => {
          const nozzle = tools.get(position)
          const slot = inventory.get(position)
          const ledgerExternal = slot?.externally_fed && slot.mapping_status
          const tool = nozzle?.type && Object.prototype.hasOwnProperty.call(rackToolNames, nozzle.type) && rackToolNames[nozzle.type]
          return <li key={position}>
            {position <= 9 ? t('slot.position', { number: position }) : t('slot.name', { number: position })}
            {nozzle && <> · {tool ? `${tool} (${nozzle.type})` : nozzle.type || t('rack.type')} · {nozzle.diameter == null ? t('rack.diameter') : `${nozzle.diameter} mm`}</>}
            {nozzle?.present === false && ' · ' + t('rack.absent')}
            {feedingSlot === position && ' · ' + t('rack.used')}
            {nozzle?.mounted && ' · ' + t('rack.mounted')}
            {slot?.externally_fed && (!renderSlot || ledgerExternal) && <SlotLabel text={t('slot.external')} />}
            {position <= 9 && <RackFilamentReading slot={slot} rawId={nozzle?.virtual_slot_id ?? 256 - position} />}
            {slot && (ledgerExternal ? <div className="flex items-center gap-1">
              {slot.color_hex && <span aria-label={t('card.spool_color')} className="inline-block h-3 w-3 rounded-full"
                style={{ backgroundColor: `#${slot.color_hex.replace(/^#/, '')}` }} />}
              <SlotLabel text={materialLabel(slot.material_type || slot.filament_type || t('slot.material'))} />
            </div> : renderSlot ? renderSlot(slot) : <div>{t('rack.slot', { value: [slot.material_type || slot.filament_type, slot.color,
              slot.color_hex && `#${slot.color_hex.replace(/^#/, '')}`, slot.remaining != null && `${slot.remaining}%`].filter(Boolean).join(', ') })}</div>)}
          </li>
        })}
      </ul>
    </section>
  }
  return <section aria-label={t('rack.installed')} className="mb-6 rounded-lg border border-[var(--brand-card-border)] p-4">
    <h2 className="font-medium">{t('rack.installed')}</h2>
    {!nozzles?.length ? <p>{t('rack.no_report')}</p> :
      <ul className="mt-2 space-y-3">{nozzles.map(nozzle => <li key={nozzle.extruder}>
        <p className="capitalize">{t('rack.side', { side: Object.prototype.hasOwnProperty.call(sides, nozzle.side) ? sides[nozzle.side] : nozzle.side })}{nozzle.present === false ? ' · ' + t('rack.missing') : ''}</p>
        <PrinterNumber as="p">{nozzle.diameter == null ? t('rack.diameter') : `${nozzle.diameter} mm`} · {nozzle.flow === 'High Flow' ? t('setupPrinter.high_flow') : nozzle.flow === 'Standard' ? t('setupPrinter.standard_flow') : nozzle.flow || t('rack.flow')} · {nozzle.material ? nozzleType(nozzle.material, t) : t('slot.material')}</PrinterNumber>
        <PrinterNumber as="p">{t('rack.wear', { value: nozzle.wear == null ? t('common.unknown') : nozzle.wear })}</PrinterNumber>
        <p className="text-xs">{before}<time dateTime={nozzle.observed_at}>{parseServerDate(nozzle.observed_at).toLocaleString(formatLocale)}</time>{after}</p>
      </li>)}</ul>}
    <p className="mt-2 text-xs">{t('rack.fresh')}</p>
  </section>
}
