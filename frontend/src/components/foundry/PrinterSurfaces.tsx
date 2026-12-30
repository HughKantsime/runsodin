import { useTranslation } from '../../contexts/I18nContext'
import { useState, type ReactNode } from 'react'
import { isRackPrinter } from '../../utils/shared'
import { useQuery } from '@tanstack/react-query'
import { printJobs } from '../../api'
import { canAccessPage } from '../../permissions'
import type { Printer } from '../../types'
import PrinterCard from './PrinterCard'
import PrinterRows from './PrinterRows'
import { activePrint, nextJob, useNow, useFoundryQueue } from './data'
import useCameraList from '../../hooks/useCameraList'
import CameraView from './CameraView'
import PlanningSkipNotice from '../printers/PlanningSkipNotice'
import PauseCause, { PauseCauseSuppressed } from '../printers/PauseCause'

export function usePrinterJobs() {
  const prints = useQuery({ queryKey: ['print-jobs', 'foundry-running'], queryFn: () => printJobs.list({ status: 'running', limit: 1000 }), refetchInterval: 30000 })
  const queue = useFoundryQueue()
  return { prints: prints.data || [], queue: queue.data || [], error: prints.isError || queue.isError }
}
export function ManagedPrinter({ printer, children, selection }: { printer: Printer; children: ReactNode; selection?: ReactNode }) {
  const { t } = useTranslation()
  const { prints, queue } = usePrinterJobs()
  const now = useNow()
  const [editingRack, setEditingRack] = useState(false)
  const rack = isRackPrinter(printer)
  return <PrinterCard showRecovery rackSlotsVisible={!editingRack} printer={printer} job={activePrint(printer, prints)} next={nextJob(printer, queue)} now={now} selection={selection} statusDetail={<>
    <PlanningSkipNotice printer={printer} />
    <PauseCause printer={printer} className="f-pause-cause" />
  </>}>
    <details className="f-management" onToggle={rack ? e => setEditingRack(e.currentTarget.open) : undefined}><summary>{t('floor.controls')}</summary><PauseCauseSuppressed.Provider value={true}>{(!rack || editingRack) && children}</PauseCauseSuppressed.Provider></details>
  </PrinterCard>
}
export function ManagedRows({ printers }: { printers: Printer[] }) {
  const { prints, queue } = usePrinterJobs()
  const now = useNow()
  return <PrinterRows showRecovery printers={printers} prints={prints} queue={queue} now={now} />
}
export function PrinterDetailOverview({ printer }: { printer: Printer }) {
  const { prints, queue } = usePrinterJobs()
  const cameras = useCameraList()
  const now = useNow()
  const available = !cameras.isError && (cameras.data || []).filter(c => c.id === printer.id)
  return <div className="f-detail-stack">
    {canAccessPage('cameras') && available && available.length > 0 && <CameraView cameras={available} printers={[printer]} prints={prints} />}
    <PrinterCard showRecovery printer={printer} job={activePrint(printer, prints)} next={nextJob(printer, queue)} now={now} slotVariant="full" />
  </div>
}
