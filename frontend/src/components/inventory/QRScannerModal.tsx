import { CustomFieldsDisplay, useCustomFieldDefinitions } from './CustomFieldsInputs'
import { materialLabel, spoolSlotNumbers } from '../../utils/shared'
import { useFoundry } from '../../hooks/themePreferences'
import SlotTile from '../foundry/SlotTile'
import jsQR from 'jsqr';
import { useState, useEffect, useRef } from 'react';
import { QrCode, Camera, X, Check, Package, Printer } from 'lucide-react';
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
  const videoRef = useRef(null);
  const canvasRef = useRef(null);
  const streamRef = useRef(null);

  const foundry = useFoundry()
  const [scanning, setScanning] = useState(false);
  const [scannedCode, setScannedCode] = useState(null);
  const [spoolData, setSpoolData] = useState<SpoolLookup | null>(null);
  const [printerList, setPrinterList] = useState([]);
  const [selectedPrinter, setSelectedPrinter] = useState(preselectedPrinter);
  const [selectedSlot, setSelectedSlot] = useState(preselectedSlot);
  const [error, setError] = useState(null);
  const [success, setSuccess] = useState(null);
  const [manualCode, setManualCode] = useState('');
  const [useManual, setUseManual] = useState(false);

  // Load printers on mount
  useEffect(() => {
    if (isOpen) {
      loadPrinters();
    }
  }, [isOpen]);

  // Start camera when modal opens
  useEffect(() => {
    if (isOpen && !useManual) {
      startCamera();
    }
    return () => stopCamera();
  }, [isOpen, useManual]);

  // Scan loop
  useEffect(() => {
    if (!scanning || !videoRef.current || !canvasRef.current) return;

    const interval = setInterval(() => {
      scanFrame();
    }, 200); // Scan 5 times per second

    return () => clearInterval(interval);
  }, [scanning]);

  const loadPrinters = async () => {
    try {
      const data = await printers.list();
      setPrinterList(data.filter(p => p.is_active));
    } catch (err: any) {
      console.error('Failed to load printers:', err);
    }
  };

  const startCamera = async () => {
    try {
      setError(null);
      const stream = await navigator.mediaDevices.getUserMedia({
        video: { facingMode: 'environment' } // Prefer back camera on mobile
      });
      streamRef.current = stream;
      if (videoRef.current) {
        videoRef.current.srcObject = stream;
        videoRef.current.play();
        setScanning(true);
      }
    } catch (err: any) {
      console.error('Camera error:', err);
      setError('Could not access camera. Use manual entry instead.');
      setUseManual(true);
    }
  };

  const stopCamera = () => {
    setScanning(false);
    if (streamRef.current) {
      streamRef.current.getTracks().forEach(track => track.stop());
      streamRef.current = null;
    }
  };

  const scanFrame = async () => {
    if (!videoRef.current || !canvasRef.current) return;

    const video = videoRef.current;
    const canvas = canvasRef.current;
    const ctx = canvas.getContext('2d');

    // Match canvas to video dimensions
    canvas.width = video.videoWidth;
    canvas.height = video.videoHeight;
    ctx.drawImage(video, 0, 0);

    // Get image data for QR scanning
    const imageData = ctx.getImageData(0, 0, canvas.width, canvas.height);

    // Use jsQR library if available, otherwise we'll need to add it
    {
      const code = jsQR(imageData.data, imageData.width, imageData.height);
      if (code && code.data) {
        handleScannedCode(code.data);
      }
    }
  };

  const handleScannedCode = async (code) => {
    // Check if it looks like our spool code format
    if (!code.startsWith('SPL-')) {
      return; // Not a spool QR code
    }

    setScanning(false);
    stopCamera();
    setScannedCode(code);

    // Look up spool details
    try {
      const data = await spools.lookup(code);
      setSpoolData(data);
    } catch (err: any) {
      setError(`Spool not found: ${code}`);
      setSpoolData(null);
    }
  };

  const handleManualSubmit = () => {
    const code = manualCode.trim().toUpperCase();
    if (code) {
      handleScannedCode(code.startsWith('SPL-') ? code : `SPL-${code}`);
    }
  };

  const handleAssign = async () => {
    if (!scannedCode || selectedPrinter === null || selectedSlot === null) {
      setError('Please select a printer and slot');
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
      setError('Failed to assign spool');
    }
  };

  const handleClose = () => {
    stopCamera();
    setScannedCode(null);
    setSpoolData(null);
    setSelectedPrinter(preselectedPrinter);
    setSelectedSlot(preselectedSlot);
    setError(null);
    setSuccess(null);
    setManualCode('');
    setUseManual(false);
    onClose();
  };

  const resetScan = () => {
    setScannedCode(null);
    setSpoolData(null);
    setError(null);
    setSuccess(null);
    if (!useManual) {
      startCamera();
    }
  };

  const selectedPrinterData = printerList.find(p => p.id === selectedPrinter);

  return (
    <Modal isOpen={isOpen} onClose={handleClose} title="Scan Spool QR" size="md" mobileSheet={false}>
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
        {!scannedCode && !success && (
          <>
            {!useManual ? (
              <div className="relative">
                <video
                  ref={videoRef}
                  className="w-full rounded-md bg-black aspect-square object-cover"
                  playsInline
                  muted
                />
                <canvas ref={canvasRef} className="hidden" />

                {/* Scanning overlay */}
                <div className="absolute inset-0 flex items-center justify-center pointer-events-none">
                  <div className="w-48 h-48 border-2 border-[var(--brand-primary)] rounded-md opacity-50" />
                </div>

                {scanning && (
                  <div className="absolute bottom-2 left-1/2 -translate-x-1/2 bg-black/70 px-3 py-1 rounded-full text-sm">
                    Scanning...
                  </div>
                )}
              </div>
            ) : (
              <div className="space-y-3">
                <label className="block text-sm text-[var(--brand-text-muted)]">Enter spool code manually:</label>
                <div className="flex gap-2">
                  <input
                    type="text"
                    value={manualCode}
                    onChange={(e) => setManualCode(e.target.value)}
                    placeholder="SPL-XXXXXXXX"
                    className="flex-1 bg-[var(--brand-input-bg)] border border-[var(--brand-card-border)] rounded-md px-3 py-2 text-sm"
                    onKeyDown={(e) => e.key === 'Enter' && handleManualSubmit()}
                  />
                  <button
                    onClick={handleManualSubmit}
                    className="px-4 py-2 bg-[var(--brand-primary)] hover:opacity-90 rounded-md text-sm"
                  >
                    Look Up
                  </button>
                </div>
              </div>
            )}

            <button
              onClick={() => setUseManual(!useManual)}
              className="w-full text-center text-sm text-[var(--brand-text-muted)] hover:text-[var(--brand-text-secondary)]"
            >
              {useManual ? '← Use camera instead' : 'Enter code manually →'}
            </button>
          </>
        )}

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
                    {spoolData.remaining_length_mm != null && ` · ${(spoolData.remaining_length_mm / 1000).toFixed(1)} m`}
                  </div>
                </div>
              </div>
              {Object.keys(spoolData.custom_fields ?? {}).length > 0 && <ScannedCustomFields spool={spoolData} />}
              <div className="mt-2 text-xs text-[var(--brand-text-muted)] font-mono">{scannedCode}</div>
            </div>

            {/* Printer selection */}
            <div>
              <label className="block text-sm text-[var(--brand-text-muted)] mb-2">Assign to printer:</label>
              <select
                value={selectedPrinter || ''}
                onChange={(e) => {
                  setSelectedPrinter(parseInt(e.target.value));
                  setSelectedSlot(null);
                }}
                className="w-full bg-[var(--brand-input-bg)] border border-[var(--brand-card-border)] rounded-md px-3 py-2 text-sm"
              >
                <option value="">Select printer...</option>
                {printerList.map(p => (
                  <option key={p.id} value={p.id}>{p.name}</option>
                ))}
              </select>
            </div>

            {/* Slot selection */}
            {selectedPrinter && selectedPrinterData && (
              <div>
                <label className="block text-sm text-[var(--brand-text-muted)] mb-2">Select slot:</label>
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
                Scan Again
              </button>
              <button
                onClick={handleAssign}
                disabled={selectedPrinter === null || selectedSlot === null}
                className="flex-1 px-4 py-2 bg-[var(--brand-primary)] hover:opacity-90 disabled:opacity-50 disabled:cursor-not-allowed rounded-md text-sm"
              >
                Assign to Slot
              </button>
            </div>
          </div>
        )}
      </div>
    </Modal>
  );
}
