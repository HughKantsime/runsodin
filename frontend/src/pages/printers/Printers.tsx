import { requestMessage } from '../../i18n/requestError'
import { useTranslation } from '../../contexts/I18nContext'
import PowerCutDialog, { type BusyPlug } from '../../components/printers/PowerCutDialog'
import { dataFolderLockMessage, type ApiError } from '../../api/client'
import CheckTarget from '../../components/ui/CheckTarget'
import PageState from '../../components/ui/PageState'
import { useFoundry } from '../../hooks/themePreferences'
import DensityToggle, { useDensity } from '../../components/foundry/DensityToggle'
import { ManagedPrinter, ManagedRows } from '../../components/foundry/PrinterSurfaces'
import useCameraList from '../../hooks/useCameraList'
import QRScannerModal from '../../components/inventory/QRScannerModal';
import { useState, useEffect, useRef } from 'react'
import { useSearchParams } from 'react-router-dom'
import { useQuery, useMutation, useQueryClient } from '@tanstack/react-query'
import { Plus, Filter, Printer as PrinterIcon } from 'lucide-react'
import clsx from 'clsx'
import toast from 'react-hot-toast'
import { runBulkUpdate } from '../../utils/bulkUpdate'
import ConfirmModal from '../../components/shared/ConfirmModal'
import { getPlugState, plugPowerOn, plugPowerOff, updatePlugConfig, removePlugConfig } from '../../api'
import { config, printers, filaments, bulkOps, spools as spoolsApi } from '../../api'
import { canDo, getCurrentUser } from '../../permissions'
import { canControlPlug } from '../../utils/plugControl'
import { useLicense } from '../../LicenseContext'
import UpgradeModal from '../../components/shared/UpgradeModal'
import { useOrg } from '../../contexts/OrgContext'
import CameraModal from '../../components/printers/CameraModal'
import PrinterCard from '../../components/printers/PrinterCard'
import PrinterModal from '../../components/printers/PrinterModal'
import { isOnline, isActivePrintState } from '../../utils/shared'
import { PageHeader, Button, SearchInput, EmptyState } from '../../components/ui'
import { usePlatePicturePreference } from '../../hooks/usePlatePicturePreference'

export default function Printers() {
  const { t } = useTranslation()
  const foundry = useFoundry()
  const [density] = useDensity()
  const [deleteConfirmId, setDeleteConfirmId] = useState(null)
  const [cameraTarget, setCameraTarget] = useState(null)
  const { data: activeCameras } = useCameraList()
  const cameraIds = new Set((activeCameras || []).map(c => c.id))
  const queryClient = useQueryClient()
  const [showModal, setShowModal] = useState(false)
  const [showUpgradeModal, setShowUpgradeModal] = useState(false)
  const [plugStates, setPlugStates] = useState<Record<number, { context: string; value: boolean | undefined; mismatch?: boolean; notice?: string | null }>>({})
  const [cut, setCut] = useState<{ id: number; context: string; busy: BusyPlug } | null>(null)
  const [plugPending, setPlugPending] = useState<Record<number, string>>({})
  const [plugOutcomes, setPlugOutcomes] = useState<Record<number, { context: string; text: string }>>({})
  const plugBusy = useRef(new Set<string>())
  const plugVersions = useRef<Record<number, number>>({})
  const mounted = useRef(false)
  const contextRef = useRef('')
  useEffect(() => { mounted.current = true; return () => { mounted.current = false } }, [])
  const handlePlugToggle = async (printerId: number, off = false, confirm = false) => {
    const context = JSON.stringify([getCurrentUser(), org.orgId])
    const target = (queryClient.getQueryData(['printers', org.orgId]) as any[])?.find(p => p.id === printerId)
    const key = `${context}:${printerId}`
    if (confirm && (cut?.context !== context || cut.id !== printerId)) return
    if (!target || !canControlPlug(target) || plugBusy.current.has(key)) return
    plugBusy.current.add(key)
    plugVersions.current[printerId] = (plugVersions.current[printerId] || 0) + 1
    setPlugPending(prev => ({ ...prev, [printerId]: context }))
    setPlugOutcomes(prev => ({ ...prev, [printerId]: { context, text: '' } }))
    const stillCurrent = () => mounted.current && contextRef.current === context
      && JSON.stringify([getCurrentUser(), org.orgId]) === context
      && ((queryClient.getQueryData(['printers', org.orgId]) as any[]) || []).some(p => p.id === printerId)
    const current = plugStates[printerId]
    const turningOff = off || (current?.context === context && current.value === true)
    try {
      const result = confirm ? await plugPowerOff(printerId, undefined, true)
        : turningOff ? await plugPowerOff(printerId) : await plugPowerOn(printerId)
      if (!stillCurrent()) return
      if (typeof result?.power_state === 'boolean' && result.accepted !== false) {
        setPlugStates(prev => ({ ...prev, [printerId]: { context, value: result.power_state as boolean } }))
        setPlugOutcomes(prev => ({ ...prev, [printerId]: { context, text: t('printers.power_confirmed') } }))
      } else if (result?.accepted === true && result.power_state === null) {
        setPlugStates(prev => ({ ...prev, [printerId]: { context, value: undefined } }))
        setPlugOutcomes(prev => ({ ...prev, [printerId]: { context, text: t('printers.power_pending') } }))
      } else {
        setPlugOutcomes(prev => ({ ...prev, [printerId]: { context, text: t('printers.power_unknown') } }))
      }
    } catch (error) {
      const { status, detail } = error as ApiError
      if (stillCurrent() && turningOff && !confirm && status === 409 && detail && typeof detail === 'object'
          && 'code' in detail && detail.code === 'plug_busy' && 'busy_printers' in detail && Array.isArray(detail.busy_printers)
          && 'hidden_count' in detail && typeof detail.hidden_count === 'number') {
        setCut({ id: printerId, context, busy: { busy_printers: detail.busy_printers, hidden_count: detail.hidden_count } })
        return
      }
      const text = confirm && detail && typeof detail === 'object' && 'code' in detail
        && detail.code === 'plug_cut_refused' && 'message' in detail && typeof detail.message === 'string'
        ? detail.message
        : dataFolderLockMessage(error) ?? t('printers.power_unknown')
      if (stillCurrent()) setPlugOutcomes(prev => ({ ...prev, [printerId]: { context, text } }))
    } finally {
      plugBusy.current.delete(key)
      plugVersions.current[printerId] = (plugVersions.current[printerId] || 0) + 1
      if (mounted.current) setPlugPending(prev => {
        if (prev[printerId] !== context) return prev
        const next = { ...prev }
        delete next[printerId]
        return next
      })
    }
  }
  const [editingPrinter, setEditingPrinter] = useState(null)
  const [cardSize, setCardSize] = useState(() => localStorage.getItem('printerCardSize') || 'M')
  const [showPlatePicture, setShowPlatePicture] = usePlatePicturePreference()
  const [orderedPrinters, setOrderedPrinters] = useState([])
  const [draggedId, setDraggedId] = useState(null)
  const [showScanner, setShowScanner] = useState(false)
  const [scannerPrinterId, setScannerPrinterId] = useState(null)
  const [searchTerm, setSearchTerm] = useState(() => sessionStorage.getItem('printers_search') || '')
  const [statusFilter, setStatusFilter] = useState(() => sessionStorage.getItem('printers_status') || 'all')
  const [typeFilter, setTypeFilter] = useState(() => sessionStorage.getItem('printers_type') || 'all')
  const [sortBy, setSortBy] = useState(() => sessionStorage.getItem('printers_sort') || 'manual')
  const [tagFilter, setTagFilter] = useState('')

  const org = useOrg()
  const plugContext = JSON.stringify([getCurrentUser(), org.orgId])
  contextRef.current = plugContext
  useEffect(() => { setCut(null) }, [plugContext])
  const { data: printersData, isLoading, isError, error, refetch } = useQuery({ queryKey: ['printers', org.orgId], queryFn: () => printers.list(false, '', org.orgId) })
  const lic = useLicense()
  const atLimit = lic.atPrinterLimit(printersData?.length || 0)
  const { data: farm } = useQuery({ queryKey: ['config'], queryFn: () => config.get(), enabled: showModal, staleTime: 30000 })
  const { data: filamentsData } = useQuery({ queryKey: ['filaments-combined'], queryFn: () => filaments.combined() })
  const { data: spoolsData } = useQuery({ queryKey: ['spools'], queryFn: () => spoolsApi.list({ status: 'active' }) })

  const mutErr = (message: (error: string) => string) => (err: Error) => toast.error(message(requestMessage(err, t) || t('common.unknown_error')))
  // The settings modal hands smart-plug settings over as `plug`; they are
  // stored by PUT/DELETE /printers/{id}/plug, not by the printer PATCH/POST.
  const savePlug = async (printerId, plug) => {
    if (plug === undefined || !printerId) return
    if (plug === null) await removePlugConfig(printerId)
    else await updatePlugConfig(printerId, plug)
  }
  const createPrinter = useMutation({ mutationFn: async ({ plug, ...data }: any) => { const created = await printers.create(data); await savePlug(created?.id, plug); return created }, onSuccess: () => { queryClient.invalidateQueries({ queryKey: ['printers'] }); setShowModal(false) }, onError: mutErr(error => t('printers.create_error', { error })) })
  const updatePrinter = useMutation({ mutationFn: async ({ id, data }: { id: number; data: Parameters<typeof printers.update>[1] & { plug?: Parameters<typeof savePlug>[1] } }) => { const { plug, ...rest } = data; const saved = await printers.update(id, rest); await savePlug(id, plug); return saved }, onSuccess: (saved) => { saved.training_warnings?.forEach(warning => toast(warning, { duration: 10000 })); queryClient.invalidateQueries({ queryKey: ['printers'] }); setShowModal(false); setEditingPrinter(null) }, onError: mutErr(error => t('printers.update_error', { error })) })
  const deletePrinter = useMutation({ mutationFn: printers.delete, onSuccess: (saved) => { saved?.training_warnings?.forEach(warning => toast(warning, { duration: 10000 })); queryClient.invalidateQueries({ queryKey: ['printers'] }) }, onError: mutErr(error => t('printers.delete_error', { error })) })
  const updateSlot = useMutation({ mutationFn: ({ printerId, slotNumber, data }: { printerId: number; slotNumber: number; data: Parameters<typeof printers.updateSlot>[2] }) => printers.updateSlot(printerId, slotNumber, data), onSuccess: () => queryClient.invalidateQueries({ queryKey: ['printers'] }), onError: mutErr(error => t('printers.slot_error', { error })) })
  const reorderPrinters = useMutation({ mutationFn: printers.reorder, onSuccess: () => queryClient.invalidateQueries({ queryKey: ['printers'] }), onError: mutErr(error => t('printers.sort_error', { error })) })

  // Bulk selection
  const [selectedPrinters, setSelectedPrinters] = useState(new Set<number>())
  const togglePrinterSelect = (id) => setSelectedPrinters(prev => {
    const next = new Set(prev)
    next.has(id) ? next.delete(id) : next.add(id)
    return next
  })
  const toggleSelectAllPrinters = (ids) => {
    setSelectedPrinters(prev => prev.size === ids.length ? new Set() : new Set(ids))
  }
  const bulkPrinterAction = useMutation({
    mutationFn: ({ action }: { action: string }) => runBulkUpdate({
      item: 'printer', t, selected: selectedPrinters, setSelected: setSelectedPrinters,
      send: ids => bulkOps.printers(ids, action),
      nameOf: id => {
        const printer = printersData?.find(printer => printer.id === id)
        return printer?.nickname || printer?.name
      },
    }),
    onSuccess: () => { queryClient.invalidateQueries({ queryKey: ['printers'] }) },
    onError: mutErr(error => t('printers.bulk_error', { error })),
  })

  useEffect(() => {
    if (printersData) setOrderedPrinters(printersData)
  }, [printersData])
  useEffect(() => {
    let retired = false
    if (printersData) printersData.filter(p => p.plug_type).forEach(async p => {
      const version = plugVersions.current[p.id] || 0
      try {
        const result = await getPlugState(p.id)
        if (!retired && mounted.current && contextRef.current === plugContext
            && JSON.stringify([getCurrentUser(), org.orgId]) === plugContext
            && !plugBusy.current.has(`${plugContext}:${p.id}`)
            && (plugVersions.current[p.id] || 0) === version) {
          setPlugStates(prev => ({ ...prev, [p.id]: { context: plugContext, value: typeof result?.power_state === 'boolean' ? result.power_state : undefined,
            mismatch: result?.power_mismatch, notice: result?.cooldown_notice ?? result?.last_skip } }))
        }
      } catch { /* An unavailable observation remains unknown. */ }
    })
    return () => { retired = true }
  }, [printersData, plugContext])

  // Persist filter state to sessionStorage
  useEffect(() => { sessionStorage.setItem('printers_search', searchTerm) }, [searchTerm])
  useEffect(() => { sessionStorage.setItem('printers_status', statusFilter) }, [statusFilter])
  useEffect(() => { sessionStorage.setItem('printers_type', typeFilter) }, [typeFilter])
  useEffect(() => { sessionStorage.setItem('printers_sort', sortBy) }, [sortBy])

  // Derive unique api_types from printers
  const apiTypes = [...new Set((printersData || []).map(p => p.api_type).filter(Boolean))]

  const allTags = [...new Set((printersData || []).flatMap(p => p.tags || []))].sort()
  const isFiltered = searchTerm || statusFilter !== 'all' || typeFilter !== 'all' || sortBy !== 'manual' || tagFilter

  const filteredPrinters = (() => {
    let list = [...(orderedPrinters || [])]
    if (searchTerm) {
      const q = searchTerm.toLowerCase()
      list = list.filter(p =>
        (p.name || '').toLowerCase().includes(q) ||
        (p.nickname || '').toLowerCase().includes(q) ||
        (p.model || '').toLowerCase().includes(q)
      )
    }
    if (statusFilter !== 'all') {
      list = list.filter(p => {
        const online = isOnline(p)
        const stage = p.print_stage && p.print_stage !== 'Idle' ? p.print_stage : null
        switch (statusFilter) {
          case 'online': return online
          case 'offline': return !online
          case 'printing': return online && isActivePrintState(p)
          case 'idle': return online && (!stage || stage === 'Idle')
          default: return true
        }
      })
    }
    if (typeFilter !== 'all') {
      list = list.filter(p => p.api_type === typeFilter)
    }
    if (tagFilter) {
      list = list.filter(p => p.tags?.includes(tagFilter))
    }
    if (sortBy !== 'manual') {
      list.sort((a, b) => {
        switch (sortBy) {
          case 'name_asc': return (a.nickname || a.name || '').localeCompare(b.nickname || b.name || '')
          case 'name_desc': return (b.nickname || b.name || '').localeCompare(a.nickname || a.name || '')
          case 'status': {
            const aOn = isOnline(a) ? 0 : 1
            const bOn = isOnline(b) ? 0 : 1
            return aOn - bOn
          }
          case 'model': return (a.model || '').localeCompare(b.model || '')
          default: return 0
        }
      })
    }
    return list
  })()

  const handleDragStart = (e, printerId) => {
    setDraggedId(printerId)
    e.dataTransfer.effectAllowed = 'move'
  }

  const handleDragOver = (e, targetId) => {
    e.preventDefault()
    if (draggedId === null || draggedId === targetId) return
    const draggedIndex = orderedPrinters.findIndex(p => p.id === draggedId)
    const targetIndex = orderedPrinters.findIndex(p => p.id === targetId)
    if (draggedIndex === targetIndex) return
    const newOrder = [...orderedPrinters]
    const [dragged] = newOrder.splice(draggedIndex, 1)
    newOrder.splice(targetIndex, 0, dragged)
    setOrderedPrinters(newOrder)
  }

  const handleDragEnd = () => {
    if (draggedId !== null) reorderPrinters.mutate(orderedPrinters.map(p => p.id))
    setDraggedId(null)
  }

  const handleSubmit = (data, printerId) => {
    if (printerId) {
      updatePrinter.mutate({ id: printerId, data })
    } else {
      createPrinter.mutate(data)
    }
  }

  const handleEdit = (printer) => {
    setEditingPrinter(printer)
    setShowModal(true)
  }

  const [params, setParams] = useSearchParams()
  useEffect(() => {
    if (!params.has('edit') || !printersData || !canDo('printers.edit')) return
    const printer = printersData.find(p => String(p.id) === params.get('edit'))
    if (printer) handleEdit(printer)
    const next = new URLSearchParams(params)
    next.delete('edit')
    setParams(next, { replace: true })
  }, [params, printersData, setParams])

  const handleCloseModal = () => {
    setShowModal(false)
    setEditingPrinter(null)
  }

  const handleSyncAms = async (printerId) => {
    try {
      await printers.syncAms(printerId)
      queryClient.invalidateQueries({ queryKey: ['printers'] })
    } catch (err: any) {
      toast.error(t('printers.sync_error'))
    }
  }

  return (
    <div className="p-4 md:p-6">
      <PageHeader icon={PrinterIcon} title={t('printers.title')} subtitle={t('printers.manage')}>
        {foundry && <DensityToggle />}
        {canDo('printers.add') && (atLimit
          ? <Button variant="secondary" icon={Plus} onClick={() => setShowUpgradeModal(true)} title={t('printers.limit', { max: lic.max_printers ?? 5 })}>
              {t('printers.add_limit', { max: lic.max_printers ?? 5 })}
            </Button>
          : <Button variant="primary" icon={Plus} onClick={() => setShowModal(true)}>
              {t('printers.add')}
            </Button>
        )}
      </PageHeader>
      {cut?.context === plugContext && <PowerCutDialog t={t} busy={cut.busy} cancel={() => setCut(null)}
        confirm={() => { setCut(null); void handlePlugToggle(cut.id, true, true) }} />}
      {printersData?.map(printer => {
        const state = plugStates[printer.id]
        if (!printer.plug_type || state?.context !== plugContext || (!state.notice && !state.mismatch)) return null
        return <div key={printer.id} className="mb-3 rounded-md border border-amber-500/50 p-3 text-sm [overflow-wrap:anywhere]">
          <strong>{printer.nickname || printer.name}</strong>
          {state.mismatch && <p role="alert">{t('printers.mismatch')}</p>}
          {state.notice && <p>{state.notice}</p>}
        </div>
      })}
      {/* Filter Toolbar */}
      {printersData?.length > 0 && (
        <div className="bg-[var(--brand-card-bg)] border border-[var(--brand-card-border)] rounded-md p-3 mb-4 md:mb-6 flex flex-wrap items-center gap-3">
          <SearchInput clearLabel={t('common.clear_search')}
            value={searchTerm}
            onChange={(e) => setSearchTerm(e.target.value)}
            placeholder={t('printers.search')}
            className="flex-1 min-w-[180px] max-w-xs"
          />
          <select aria-label={t('printers.by_status')} value={statusFilter} onChange={(e) => setStatusFilter(e.target.value)} className="max-w-full bg-[var(--brand-input-bg)] border border-[var(--brand-card-border)] rounded-md px-2 py-1.5 text-sm">
            <option value="all">{t('common.all_status')}</option>
            <option value="online">{t('printers.online')}</option>
            <option value="offline">{t('printers.offline')}</option>
            <option value="printing">{t('jobs.printing')}</option>
            <option value="idle">{t('printers.idle')}</option>
          </select>
          {apiTypes.length > 1 && (
            <select aria-label={t('printers.by_type')} value={typeFilter} onChange={(e) => setTypeFilter(e.target.value)} className="max-w-full bg-[var(--brand-input-bg)] border border-[var(--brand-card-border)] rounded-md px-2 py-1.5 text-sm">
              <option value="all">{t('printers.all_types')}</option>
              {apiTypes.map(type => (
                <option key={type} value={type}>{type === 'bambu' ? 'Bambu' : type === 'moonraker' ? 'Moonraker' : type === 'prusalink' ? 'PrusaLink' : type === 'elegoo' ? 'Elegoo' : type === 'anycubic_lan' ? 'Anycubic LAN' : type === 'octoprint' ? 'OctoPrint' : type === 'elegoo_cc2' ? t('printers.cc2') : type === 'ultimaker' ? 'Ultimaker' : type === 'raise3d' ? 'Raise3D' : type}</option>
              ))}
            </select>
          )}
          {allTags.length > 0 && (
            <select aria-label={t('printers.by_tag')} value={tagFilter} onChange={(e) => setTagFilter(e.target.value)} className="max-w-full bg-[var(--brand-input-bg)] border border-[var(--brand-card-border)] rounded-md px-2 py-1.5 text-sm">
              <option value="">{t('printers.all_tags')}</option>
              {allTags.map(t => <option key={t} value={t}>{t}</option>)}
            </select>
          )}
          <select aria-label={t('printers.sort')} value={sortBy} onChange={(e) => setSortBy(e.target.value)} className="max-w-full bg-[var(--brand-input-bg)] border border-[var(--brand-card-border)] rounded-md px-2 py-1.5 text-sm">
            <option value="manual">{t('printers.manual')}</option>
            <option value="name_asc">{t('printers.az')}</option>
            <option value="name_desc">{t('printers.za')}</option>
            <option value="status">{t('printers.online_first')}</option>
            <option value="model">{t('printers.model')}</option>
          </select>
          {isFiltered && (
            <span className="text-xs" style={{ color: 'var(--brand-text-secondary)' }}>
              {t('printers.showing', { count: orderedPrinters.length, shown: filteredPrinters.length, total: orderedPrinters.length })}
            </span>
          )}
          {!foundry && <label className="flex items-center gap-1.5 text-xs cursor-pointer" style={{ color: 'var(--brand-text-secondary)' }}>
            <input type="checkbox" checked={showPlatePicture} onChange={(e) => setShowPlatePicture(e.target.checked)} className="rounded border-[var(--brand-card-border)]" />
            {t('printers.picture')}
          </label>}
          {!foundry && <div className="flex items-center gap-0.5 ml-auto border border-[var(--brand-card-border)] rounded-md overflow-hidden">
            {['S', 'M', 'L', 'XL'].map(size => (
              <button
                key={size}
                onClick={() => { setCardSize(size); localStorage.setItem('printerCardSize', size) }}
                className={`px-2 py-1.5 text-xs font-medium transition-colors ${cardSize === size ? 'bg-[var(--brand-primary)] text-[var(--brand-on-primary)]' : 'bg-[var(--brand-input-bg)] text-[var(--brand-text-secondary)] hover:bg-[var(--brand-card-border)]'}`}
              >
                {size}
              </button>
            ))}
          </div>}
        </div>
      )}

      {isError ? (
        <PageState kind="error" role="alert" className="text-center py-12">
          <p>{t('printers.load_error', { error: requestMessage(error, t) || t('common.unknown_error') })}</p>
          <Button onClick={() => refetch()}>{t('common.retry')}</Button>
        </PageState>
      ) : isLoading ? (
        <PageState kind="loading" className="text-center py-12 text-sm" style={{ color: 'var(--brand-text-muted)' }}>{t('printers.loading')}</PageState>
      ) : printersData?.length === 0 ? (
        <div className="bg-[var(--brand-card-bg)] rounded-md border border-[var(--brand-card-border)]">
          <EmptyState icon={PrinterIcon} title={t('printers.empty')} description={t('printers.begin')}>
            {canDo('printers.add') && !atLimit && (
              <Button variant="primary" icon={Plus} onClick={() => setShowModal(true)}>
                {t('setup.add_printer')}
              </Button>
            )}
          </EmptyState>
        </div>
      ) : (
        <>
        {selectedPrinters.size > 0 && canDo('printers.edit') && (
          <div className="flex flex-wrap items-center gap-3 mb-4 p-3 bg-[var(--brand-primary)]/10 border border-[var(--brand-primary)]/30 rounded-md">
            <span className="text-sm" style={{ color: 'var(--brand-text-secondary)' }}>{t('common.selected', { count: selectedPrinters.size })}</span>
            <Button variant="success" size="sm" disabled={bulkPrinterAction.isPending} onClick={() => bulkPrinterAction.mutate({ action: 'enable' })}>{t('printers.enable')}</Button>
            <Button variant="warning" size="sm" disabled={bulkPrinterAction.isPending} onClick={() => bulkPrinterAction.mutate({ action: 'disable' })}>{t('printers.disable')}</Button>
            <Button variant="tertiary" size="sm" onClick={() => setSelectedPrinters(new Set())}>{t('common.clear')}</Button>
          </div>
        )}
        {canDo('printers.edit') && filteredPrinters.length > 0 && (
          <div className="flex items-center gap-2 mb-3">
            <label className="flex items-center gap-1.5 text-xs cursor-pointer" style={{ color: 'var(--brand-text-secondary)' }}>
              <input type="checkbox" checked={selectedPrinters.size === filteredPrinters.length && filteredPrinters.length > 0} onChange={() => toggleSelectAllPrinters(filteredPrinters.map(p => p.id))} className="rounded border-[var(--brand-card-border)]" />
              {t('common.select_all')}
            </label>
          </div>
        )}
        {foundry && <div className="f-fleet" data-density={density}><div className="f-compact"><ManagedRows printers={filteredPrinters} /></div></div>}
        <DensityCards foundry={foundry} density={density}>
        <div className={foundry ? 'f-card-grid' : clsx('grid gap-4 md:gap-6 items-start', {
          'grid-cols-1 sm:grid-cols-2 lg:grid-cols-3 xl:grid-cols-4': cardSize === 'S',
          'grid-cols-1 lg:grid-cols-2 xl:grid-cols-3': cardSize === 'M',
          'grid-cols-1 lg:grid-cols-2': cardSize === 'L',
          'grid-cols-1': cardSize === 'XL',
        })}>
          {filteredPrinters.map((printer) => (
            <div key={printer.id} className="relative">
              <PrinterPresentation foundry={foundry} printer={printer} selection={canDo('printers.edit') && (
                <CheckTarget><input aria-label={t('printers.select', { name: printer.nickname || printer.name })}
                  type="checkbox"
                  checked={selectedPrinters.has(printer.id)}
                  onChange={() => togglePrinterSelect(printer.id)}
                  className={foundry ? "rounded border-[var(--brand-card-border)]" : "absolute top-3 left-3 z-10 rounded border-[var(--brand-card-border)]"}
                /></CheckTarget>
              )}><PrinterCard
                printer={printer}
                allFilaments={filamentsData}
                spools={spoolsData}
                onDelete={(id) => setDeleteConfirmId(id)}
                onToggleActive={(id, active) => updatePrinter.mutate({ id, data: { is_active: active } })}
                onUpdateSlot={(pid, slot, data) => {
                  if (Object.keys(data).length === 0) queryClient.invalidateQueries({ queryKey: ['printers'] })
                  else updateSlot.mutate({ printerId: pid, slotNumber: slot, data })
                }}
                onEdit={handleEdit}
                onSyncAms={handleSyncAms}
                hasCamera={cameraIds.has(printer.id)}
                showPlatePicture={!foundry && showPlatePicture}
                onCameraClick={setCameraTarget}
                isDragging={draggedId === printer.id}
                onDragStart={isFiltered ? undefined : (e) => handleDragStart(e, printer.id)}
                onDragOver={isFiltered ? undefined : (e) => handleDragOver(e, printer.id)}
                onDragEnd={isFiltered ? undefined : handleDragEnd}
                onScanSpool={() => { setScannerPrinterId(printer.id); setShowScanner(true); }}
                onPlugToggle={handlePlugToggle}
                plugStates={Object.fromEntries(Object.entries(plugStates).filter(([, entry]) => entry.context === plugContext).map(([id, entry]) => [id, entry.value]))}
                plugPending={plugPending[printer.id] === plugContext}
                plugOutcome={plugOutcomes[printer.id]?.context === plugContext ? plugOutcomes[printer.id].text : ''}
              /></PrinterPresentation>
            </div>
          ))}
          {filteredPrinters.length === 0 && orderedPrinters.length > 0 && (
            <div className="col-span-full bg-[var(--brand-card-bg)] rounded-md border border-[var(--brand-card-border)]">
              <EmptyState icon={Filter} title={t('printers.no_match')} />
            </div>
          )}
        </div>
        </DensityCards>
        </>
      )}
      <PrinterModal defaultBedClear={farm?.attended_hours?.bed_clear_minutes} isOpen={showModal} onClose={handleCloseModal} onSubmit={handleSubmit} printer={editingPrinter}
        onCameraFound={() => {
          queryClient.invalidateQueries({ queryKey: ['printers'] })
          queryClient.invalidateQueries({ queryKey: ['cameras'] })
        }} />
      {cameraTarget && <CameraModal printer={cameraTarget} onClose={() => setCameraTarget(null)} />}
      {showScanner && (
        <QRScannerModal
          isOpen={showScanner}
          onClose={() => setShowScanner(false)}
          preselectedPrinter={scannerPrinterId}
          onAssigned={() => {
            setShowScanner(false);
            queryClient.invalidateQueries({ queryKey: ['printers'] });
          }}
        />
      )}
      <UpgradeModal isOpen={showUpgradeModal} onClose={() => setShowUpgradeModal(false)} resource="printers" />
      <ConfirmModal cancelText={t('common.cancel')}
        open={!!deleteConfirmId}
        onConfirm={() => { deletePrinter.mutate(deleteConfirmId); setDeleteConfirmId(null) }}
        onCancel={() => setDeleteConfirmId(null)}
        title={t('printers.delete')}
        message={t('printers.delete_prompt')}
        confirmText={t('common.delete')}
        confirmVariant="danger"
      />
    </div>
  )
}

function PrinterPresentation({ foundry, printer, children, selection }) {
  return foundry ? <ManagedPrinter printer={printer} selection={selection}>{children}</ManagedPrinter> : <>{selection}{children}</>
}
function DensityCards({ foundry, density, children }) {
  return foundry ? <div className="f-fleet" data-density={density}><div className="f-comfortable">{children}</div></div> : <>{children}</>
}
