import { useTranslation } from '../../contexts/I18nContext'
import { CustomFieldsDisplay, useCustomFieldDefinitions } from './CustomFieldsInputs'
import { usedLengthText } from './spoolLength'
import { materialLabel, spoolSlotNumbers } from '../../utils/shared'
import { useFoundry } from '../../hooks/themePreferences'
import SlotTile from '../foundry/SlotTile'
import CodeScanner from '../ui/CodeScanner'
import { useState, useEffect } from 'react';
import { Check } from 'lucide-react';
import { spools, printers } from '../../api';
import type { SpoolLookup } from '../../types/inventory';
import { getColorName } from '../../utils/colorNames';
import { Modal } from '../ui';

/**
 * QR Scanner Modal
 *
 * Opens camera to scan spool QR codes and assign them to printer slots.
 * Works on mobile (phone camera) and desktop (webcam).
 *
 * Usage:
 *   <QRScannerModal
 *     isOpen={showScanner}
 *     onClose={() => setShowScanner(false)}
 *     onAssigned={(result) => console.log('Assigned:', result)}
 *   />
 */

function ScannedCustomFields({ spool }: { spool: SpoolLookup }) {
  const { data } = useCustomFieldDefinitions('spool', { spool_id: spool.id })
  return <CustomFieldsDisplay values={spool.custom_fields} definitions={data ?? []} />
}

export default function QRScannerModal({ isOpen, onClose, onAssigned, preselectedPrinter = null, preselectedSlot = null }: { isOpen: boolean; onClose: () => void; onAssigned?: (result: any) => void; preselectedPrinter?: number | null; preselectedSlot?: number | null }) {
  const { t } = useTranslation()
  const foundry = useFoundry()
  const [scannedCode, setScannedCode] = useState(null);
  const [spoolData, setSpoolData] = useState<SpoolLookup | null>(null);
  const [printerList, setPrinterList] = useState([]);
  const [selectedPrinter, setSelectedPrinter] = useState(preselectedPrinter);
  const [selectedSlot, setSelectedSlot] = useState(preselectedSlot);
  const [error, setError] = useState(null);
  const [success, setSuccess] = useState(null);
  // Load printers on mount
  useEffect(() => {
    if (isOpen) {
      loadPrinters();
    }
  }, [isOpen]);

  const loadPrinters = async () => {
    try {
      const data = await printers.list();
      setPrinterList(data.filter(p => p.is_active));
    } catch (err: any) {
      console.error('Failed to load printers:', err);
    }
  };

  const handleScannedCode = async (code) => {
    // Check if it looks like our spool code format
    if (!code.startsWith('SPL-')) {
      return; // Not a spool QR code
    }

    setScannedCode(code);

    // Look up spool details
    try {
      const data = await spools.lookup(code);
      setSpoolData(data);
    } catch (err: any) {
      setError(t('spoolTag.not_found', { code }));
      setSpoolData(null);
      return false;
    }
  };

  const handleAssign = async () => {
    if (!scannedCode || selectedPrinter === null || selectedSlot === null) {
      setError(t('spoolTag.required'));
      return;
    }

    try {
      setError(null);
      const result = await spools.scanAssign(scannedCode, selectedPrinter, selectedSlot);

      if (result.success) {
        setSuccess(result.message);
        if (onAssigned) {
          onAssigned(result);
        }
        // Auto-close after success
        setTimeout(() => {
          handleClose();
        }, 1500);
      } else {
        setError(result.message);
      }
    } catch (err: any) {
      setError(t('spoolTag.assign_failed'));
    }
  };

  const handleClose = () => {
    setScannedCode(null);
    setSpoolData(null);
    setSelectedPrinter(preselectedPrinter);
    setSelectedSlot(preselectedSlot);
    setError(null);
    setSuccess(null);
    onClose();
  };

  const resetScan = () => {
    setScannedCode(null);
    setSpoolData(null);
    setError(null);
    setSuccess(null);
  };

  const selectedPrinterData = printerList.find(p => p.id === selectedPrinter);

  return (
    <Modal closeLabel={t('common.close')} isOpen={isOpen} onClose={handleClose} title={t('spoolTag.qr')} size="md" mobileSheet={false}>
      <div className="space-y-4">
        {/* Success message */}
        {success && (
          <div className="bg-green-900/50 border border-green-700 rounded-md p-4 flex items-center gap-3">
            <Check className="w-6 h-6 text-green-400" />
            <span className="text-green-300">{success}</span>
          </div>
        )}

        {/* Error message */}
        {error && (
          <div className="bg-red-900/50 border border-red-700 rounded-md p-3 text-red-300 text-sm">
            {error}
          </div>
        )}

        {/* Camera / Scanner view */}
        <CodeScanner active={isOpen} hidden={Boolean(scannedCode || success)} label={t('spoolTag.manual')} placeholder="SPL-XXXXXXXX"
          onCameraError={setError} submitLabel={t('spoolTag.lookup')} onCode={handleScannedCode} normalizeTyped={text => {
            const upper = text.toUpperCase()
            return upper.startsWith('SPL-') ? upper : 'SPL-' + upper
          }} />

        {/* Scanned spool info */}
        {scannedCode && spoolData && !success && (
          <div className="space-y-4">
            <div className="bg-[var(--brand-input-bg)] rounded-md p-4">
              <div className="flex items-center gap-3">
                <div
                  className="w-10 h-10 rounded-md border border-[var(--brand-card-border)]"
                  style={{ backgroundColor: spoolData.color_hex || '#666' }}
                />
                <div>
                  <div className="font-medium">{spoolData.name}{spoolData.color_hex && <span className="text-[var(--brand-text-muted)] ml-2">({getColorName(spoolData.color_hex)})</span>}</div>
                  <div className="text-sm text-[var(--brand-text-muted)]">
                    {spoolData.brand} {spoolData.material && materialLabel(spoolData.material)} • {spoolData.remaining_weight ?? spoolData.initial_weight}g
                    {spoolData.remaining_length_mm != null && ` · ${(spoolData.remaining_length_mm / 1000).toFixed(1)} m${usedLengthText(spoolData, t)}`}
                  </div>
                </div>
              </div>
              {Object.keys(spoolData.custom_fields ?? {}).length > 0 && <ScannedCustomFields spool={spoolData} />}
              <div className="mt-2 text-xs text-[var(--brand-text-muted)] font-mono">{scannedCode}</div>
            </div>

            {/* Printer selection */}
            <div>
              <label className="block text-sm text-[var(--brand-text-muted)] mb-2">{t('spoolTag.assign')}</label>
              <select
                value={selectedPrinter || ''}
                onChange={(e) => {
                  setSelectedPrinter(parseInt(e.target.value));
                  setSelectedSlot(null);
                }}
                className="w-full bg-[var(--brand-input-bg)] border border-[var(--brand-card-border)] rounded-md px-3 py-2 text-sm"
              >
                <option value="">{t('spoolForm.pick_printer')}</option>
                {printerList.map(p => (
                  <option key={p.id} value={p.id}>{p.name}</option>
                ))}
              </select>
            </div>

            {/* Slot selection */}
            {selectedPrinter && selectedPrinterData && (
              <div>
                <label className="block text-sm text-[var(--brand-text-muted)] mb-2">{t('spoolTag.select')}</label>
                <div className="grid grid-cols-4 gap-2">
                  {foundry ? (selectedPrinterData.filament_slots || []).map(slot => <button type="button" key={slot.slot_number} className="f-slot-button" aria-pressed={selectedSlot === slot.slot_number} onClick={() => setSelectedSlot(slot.slot_number)}>
                    <SlotTile expandable={false} slot={slot} apiType={selectedPrinterData.api_type} />
                  </button>) : (spoolSlotNumbers(selectedPrinterData, 4).map(n => (
                    <button
                      key={n}
                      onClick={() => setSelectedSlot(n)}
                      className={`p-3 rounded-md border text-sm font-medium transition-colors ${
                        selectedSlot === n
                          ? 'bg-[var(--brand-primary)] border-[var(--brand-primary)] text-white'
                          : 'bg-[var(--brand-input-bg)] border-[var(--brand-card-border)] hover:border-[var(--brand-text-muted)]'
                      }`}
                    >
                      {n}
                      {selectedPrinterData.filament_slots?.find(s => s.slot_number === n)?.reported_by_printer === false &&
                        <span className="block text-xs [overflow-wrap:anywhere]">{t('slot.missing')}</span>}
                    </button>
                  )))}
                </div>
              </div>
            )}

            {/* Actions */}
            <div data-modal-footer className="flex gap-2">
              <button
                onClick={resetScan}
                className="flex-1 px-4 py-2 bg-[var(--brand-input-bg)] hover:bg-[var(--brand-card-border)] rounded-md text-sm"
              >
                {t('spoolTag.again')}
              </button>
              <button
                onClick={handleAssign}
                disabled={selectedPrinter === null || selectedSlot === null}
                className="flex-1 px-4 py-2 bg-[var(--brand-primary)] hover:opacity-90 disabled:opacity-50 disabled:cursor-not-allowed rounded-md text-sm"
              >
                {t('spoolTag.to_slot')}
              </button>
            </div>
          </div>
        )}
      </div>
    </Modal>
  );
}
