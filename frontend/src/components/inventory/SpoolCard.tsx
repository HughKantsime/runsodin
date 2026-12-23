import SpoolColor, { colorCode } from './SpoolColor'
import { useTranslation } from '../../contexts/I18nContext'
import SpoolHistory from './SpoolHistory'
import { SpoolDeliveries } from './SpoolmanDeliveries'
import PrinterGramReading from './PrinterGramReading'
import { SpoolMatchNotice } from './RfidMatchNotice'
import { materialLabel } from '../../utils/shared'
import { useState } from 'react'
import { createPortal } from 'react-dom'
import { useTextOverflow } from '../../hooks/useTextOverflow'
import Modal from '../ui/Modal'
import clsx from 'clsx'
import PurchaseEvidenceAction from './PurchaseEvidenceModal'
import { Printer as PrinterIcon, Package, QrCode, Scale, Archive, Pencil, Droplets } from 'lucide-react'
import { canDo } from '../../permissions'
import { ProgressBar, Button, SpoolRing } from '../ui'
import type { Spool, Printer, CustomFieldDefinition } from '../../types'
import { useFoundry } from '../../hooks/themePreferences'
import { effectiveDefinitions, CustomFieldsDisplay } from './CustomFieldsInputs'
import { usedLengthText } from './spoolLength'

const HYGROSCOPIC_TYPES = new Set([
  'PA', 'NYLON_CF', 'NYLON_GF', 'PPS', 'PPS_CF',
  'PETG', 'PCTG', 'PETG_CF', 'PC', 'PC_ABS', 'PC_CF', 'TPU', 'PVA',
])

interface SpoolCardProps {
  deliveryCount?: number
  spool: Spool
  onLoad: (spool: Spool) => void
  onUnload: (spool: Spool) => void
  onUse: (spool: Spool) => void
  onArchive: (spool: Spool) => void
  onEdit: (spool: Spool) => void
  onSetSealed?: (change: { id: number; sealed: boolean }) => void
  onDry: (spool: Spool) => void
  printers?: Printer[]
  customFieldDefs?: CustomFieldDefinition[]
}
export default function SpoolCard({ deliveryCount, spool, onLoad, onUnload, onUse, onArchive, onEdit, onSetSealed, onDry, printers, customFieldDefs }: SpoolCardProps) {
  const { t } = useTranslation()
  const foundry = useFoundry()
  const hex = colorCode(spool.color_hex) || colorCode(spool.filament_color_hex)
  const color = <SpoolColor label={spool.color_name || (!hex ? t('spools.unknown_color') : null)} hex={hex} />
  const fullName = `${spool.filament_brand || ''} ${spool.filament_name || ''}`.trim()
  const { ref: titleRef, overflow: titleClamped } = useTextOverflow<HTMLSpanElement>(fullName)
  const [nameOpen, setNameOpen] = useState(false)
  const title = <span ref={titleRef} className="line-clamp-2 md:line-clamp-3 break-normal [overflow-wrap:break-word]">{fullName}</span>
  const nameControl = titleClamped && <button type="button" className="min-h-11 text-xs underline text-[var(--brand-primary)]"
    aria-expanded={nameOpen} onClick={event => { event.stopPropagation(); setNameOpen(true) }}>{t('spools.full_name')}</button>
  // The server sends remaining_weight_g = null when the balance is unknown (percent_remaining is then 0).
  // A row that still reports a percentage is known, even without the gram figure.
  const unknownRemaining = spool.remaining_weight_g == null && !(Number(spool.percent_remaining) > 0)
  const percentRemaining = spool.percent_remaining || 0
  // An unmeasured spool never warns; the server's flag wins when it is sent.
  const isLow = !unknownRemaining && (spool.is_low_stock ?? percentRemaining < 20)
  const isEmpty = spool.status === 'empty'
  const isArchived = spool.status === 'archived'
  const canEdit = canDo('spools.edit')
  const canArchive = canDo('spools.delete') && !isArchived
  const orgWriteAllowed = spool.org_write_allowed !== false

  return (
    <div
      className={clsx(
        "rounded-md p-3 md:p-4 border border-[var(--brand-card-border)] hover:border-[var(--brand-card-border)] transition-colors",
        isArchived && "opacity-50"
      )}
      style={{ background: 'var(--brand-card-bg)', boxShadow: 'var(--brand-card-shadow)' }}
    >
      <div className="flex items-start justify-between mb-3">
        <div className={foundry ? 'f-spool-identity' : 'flex items-center gap-2 md:gap-3 min-w-0'}>
          <SpoolRing
            color={hex || '#888'}
            material={foundry ? undefined : spool.filament_material}
            className={foundry ? 'f-spool-ring' : undefined}
            level={unknownRemaining ? null : percentRemaining}
            lowStock={unknownRemaining ? false : spool.is_low_stock ?? undefined}
            empty={isEmpty}
            size={32}
          />
          {foundry ? <div className="f-spool-copy">
            <h3 className="font-medium">{title}</h3>
            <p className={`text-sm ${spool.color_name ? '' : 'whitespace-nowrap'}`}>{color}</p>
            <p className="text-sm text-[var(--brand-text-muted)]">{spool.filament_material && materialLabel(spool.filament_material)}</p>
          </div> : <div className="min-w-0">
            <h3 className="font-medium text-[var(--brand-text-primary)] text-sm md:text-base">
              {title}
              <span className={`block text-sm ${spool.color_name ? '' : 'whitespace-nowrap'}`}>{color}</span>
            </h3>
            <p className="text-xs md:text-sm text-[var(--brand-text-muted)]">{spool.filament_material && materialLabel(spool.filament_material)}</p>
          </div>}
        </div>
        <span className={clsx(
          "px-2 py-1 rounded-md text-xs font-medium shrink-0 ml-2",
          spool.status === 'active' ? "bg-green-500/20 text-green-400" :
          spool.status === 'empty' ? "bg-red-500/20 text-red-400" :
          "bg-[var(--brand-input-bg)]/30 text-[var(--brand-text-muted)]"
        )}>
          {({ active: t('spools.active_status'), empty: t('spools.empty_status'), archived: t('spools.archived_status') })[spool.status] ?? spool.status}
        </span>
      </div>

      {spool.sealed && <p className="mb-2 text-xs font-medium">{t('spools.sealed')}</p>}
      {nameControl}
      {nameOpen && createPortal(<Modal closeLabel={t('common.close')} isOpen title={t('spools.filament_name')} onClose={() => setNameOpen(false)}>
        <p className="break-words">{fullName}</p>
      </Modal>, document.body)}

      {(spool.spoolman_spool_id != null || deliveryCount != null) && (
        <SpoolDeliveries spoolId={spool.id} count={deliveryCount} />
      )}

      {/* Weight bar */}
      <div className="mb-3">
        <div className="flex flex-wrap justify-between gap-x-2 text-xs md:text-sm mb-1">
          <span className="text-[var(--brand-text-muted)]">{spool.printer_reading ? t('spools.balance') : t('spools.remaining')}</span>
          <span className="text-[var(--brand-text-secondary)]">{unknownRemaining
            ? (spool.printer_reading ? t('common.unknown') : spool.location_printer_id ? t('slot.not_measured') : t('spools.unmeasured'))
            : `${spool.remaining_weight_g != null ? `${spool.remaining_weight_g.toFixed(0)}g` : `${Math.round(percentRemaining)}%`}${spool.initial_weight_g != null ? ` / ${spool.initial_weight_g.toFixed(0)}g` : ''}${spool.remaining_length_mm != null ? ` · ${(spool.remaining_length_mm / 1000).toFixed(1)} m${usedLengthText(spool, t)}` : ''}`}</span>
        </div>
        <PrinterGramReading reading={spool.printer_reading} balance={spool.remaining_weight_g} />
        {!unknownRemaining && <ProgressBar
          label={t('printers.progress')}
          value={percentRemaining}
          color={isEmpty ? 'red' : isLow ? 'yellow' : 'green'}
          size="md"
        />}
      </div>

      {/* Location */}
      <div className="text-xs md:text-sm text-[var(--brand-text-muted)] mb-3">
        {spool.location_printer_id ? (
          <span className="flex items-center gap-1">
            <PrinterIcon size={14} />
            {t('spools.position', { printer: printers?.find(p => p.id === spool.location_printer_id)?.nickname || printers?.find(p => p.id === spool.location_printer_id)?.name || t('spools.printer', { id: spool.location_printer_id }), slot: spool.location_slot ?? '' })}
          </span>
        ) : spool.storage_location ? (
          <span className="flex items-center gap-1">
            <Package size={14} />
            {spool.storage_location}
          </span>
        ) : (
          <span className="text-[var(--brand-text-muted)]">{t('spools.unset_location')}</span>
        )}
      </div>

      {/* QR Code */}
      <div className="text-xs text-[var(--brand-text-muted)] mb-3 font-mono truncate">
        {spool.qr_code}
      </div>

      {spool.tags && spool.tags.length > 0 && (
        <div className="mb-3">
          <div className="text-xs text-[var(--brand-text-muted)] mb-1">{t('spools.tags')}</div>
          <ul className="flex flex-wrap gap-1">
            {spool.tags.map(tag => (
              <li
                key={tag.uid}
                className="px-2 py-0.5 rounded bg-[var(--brand-input-bg)] border border-[var(--brand-card-border)] text-xs font-mono text-[var(--brand-text-secondary)] break-all"
              >
                {tag.uid}{tag.label ? ` (${tag.label})` : ''}
              </li>
            ))}
          </ul>
        </div>
      )}

      {spool.pa_profile && (
        <div className="text-xs text-[var(--brand-text-muted)] mb-3">
          {t('spools.pa')} <span className="font-mono">{spool.pa_profile}</span>
        </div>
      )}

      <CustomFieldsDisplay values={spool.custom_fields} definitions={customFieldDefs && effectiveDefinitions(customFieldDefs, spool.org_id)} />

      {/* Hygroscopic indicator */}
      {HYGROSCOPIC_TYPES.has(spool.filament_material) && (
        <div className="flex items-center gap-1.5 mb-3 text-xs text-amber-400">
          <Droplets size={12} />
          <span>{t('spools.hygroscopic')}</span>
        </div>
      )}

      <SpoolMatchNotice spool={spool} />
      <PurchaseEvidenceAction spool={spool} />
      <SpoolHistory key={spool.id} spoolId={spool.id} />

      {/* Actions */}
      {!orgWriteAllowed && (canEdit || canArchive) && (
        <p className="mb-2 text-xs text-[var(--brand-text-muted)]">{t('spools.shared')}</p>
      )}
      <div className="flex gap-1.5 md:gap-2 flex-wrap">
        {canEdit && spool.location_printer_id ? (
          <Button variant="secondary" size="sm" icon={Package} onClick={() => onUnload(spool)} title={t('spools.unload_tip')}>
            <span className="hidden lg:inline">{t('spools.unload')}</span>
          </Button>
        ) : canEdit ? (
          <Button variant="primary" size="sm" icon={PrinterIcon} onClick={() => onLoad(spool)} title={t('spools.load_tip')}>
            <span className="hidden lg:inline">{t('spools.load')}</span>
          </Button>
        ) : null}
        <a
          href={`/api/spools/${spool.id}/label`}
          aria-label={t('spools.print_for', { name: spool.filament_name || spool.qr_code || t('spools.number', { id: spool.id }) })}
          target="_blank"
          rel="noopener noreferrer"
          className="px-2 md:px-3 py-1 text-xs rounded-md gap-1.5 bg-[var(--brand-input-bg)] hover:bg-[var(--brand-card-border)] text-[var(--brand-text-secondary)] inline-flex items-center justify-center font-medium transition-colors"
        >
          <QrCode size={14} />
          <span className="hidden lg:inline">{t('spools.label')}</span>
        </a>
        {onSetSealed && spool.org_write_allowed && canEdit && <Button variant="secondary" size="sm"
          onClick={() => onSetSealed({ id: spool.id, sealed: !spool.sealed })}>
          {spool.sealed ? t('spools.mark_open') : t('spools.mark_sealed')}
        </Button>}
        {orgWriteAllowed && canEdit && <Button variant="secondary" size="sm" icon={Pencil} onClick={() => onEdit(spool)} title={t('spools.edit')}>
          <span className="hidden lg:inline">{t('common.edit')}</span>
        </Button>}
        {canEdit && <Button variant="secondary" size="sm" icon={Scale} onClick={() => onUse(spool)} title={t('spools.record')}>
          <span className="hidden lg:inline">{t('spools.use')}</span>
        </Button>}
        {canEdit && <Button variant="secondary" size="sm" icon={Droplets} onClick={() => onDry(spool)} title={t('spools.log_dry')} className="hover:bg-amber-900 hover:text-amber-400">
          <span className="hidden lg:inline">{t('spools.dry')}</span>
        </Button>}
        {orgWriteAllowed && canArchive && (
          <Button variant="secondary" size="sm" icon={Archive} onClick={() => onArchive(spool)} title={t('spools.archive')} className="hover:bg-red-900 hover:text-red-400">
            <span className="hidden lg:inline">{t('spools.archive')}</span>
          </Button>
        )}
      </div>
    </div>
  )
}
