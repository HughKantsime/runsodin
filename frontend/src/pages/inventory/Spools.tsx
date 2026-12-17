import { requestMessage } from '../../i18n/requestError'
import { useTranslation } from '../../contexts/I18nContext'
import LabelDesigner from './LabelDesigner'
import PrintLabelSheets from '../../components/inventory/PrintLabelSheets'
import PageState from '../../components/ui/PageState'
import { useState, useCallback, useEffect, useRef } from 'react'
import { useNewItemShortcut } from '../../hooks/useNewItemShortcut'
import { Link, useSearchParams } from 'react-router-dom'
import { useQuery, useMutation, useQueryClient } from '@tanstack/react-query'
import { Plus, Package, Beaker, AlertTriangle, Download, Tag } from 'lucide-react'
import toast from 'react-hot-toast'
import { runBulkUpdate } from '../../utils/bulkUpdate'
import { canDo } from '../../permissions'
import { useOrg } from '../../contexts/OrgContext'
import { bulkOps, config as configApi, spools as spoolsApi, filaments as filamentApi, printers as printersApi } from '../../api'
import { PageHeader, StatCard, SearchInput, TabBar, Button, EmptyState, Modal } from '../../components/ui'
import ConfirmModal from '../../components/shared/ConfirmModal'
import FilamentLibraryView from '../../components/inventory/FilamentLibraryView'
import SpoolFilters, { matchingSpools, readSpoolFilters } from '../../components/inventory/SpoolFilters'
import { useDeliverySummary } from '../../components/inventory/SpoolmanDeliveries'
import SpoolGrid from '../../components/inventory/SpoolGrid'
import InventoryExport from '../../components/inventory/InventoryExport'
import { CreateSpoolModal, LoadSpoolModal, UseSpoolModal, DryingModal } from '../../components/inventory/SpoolModals'
import { purchaseAudience, type PurchasePrincipal } from '../../components/inventory/PurchaseEvidenceModal'
import { EditSpoolModal } from '../../components/inventory/SpoolEditModals'
import { RfidMatches } from '../../components/inventory/RfidMatchNotice'
import RfidOnboarding from '../../components/inventory/RfidOnboarding'
import FilamentDemand from '../../components/inventory/FilamentDemand'
import StockReliability from '../../components/inventory/StockReliability'
import InventoryConflicts from '../../components/inventory/InventoryConflicts'
import SpoolmanLinkConflicts from '../../components/inventory/SpoolmanLinkConflicts'
import SpoolmanImportModal from '../../components/inventory/SpoolmanImportModal'
import FindByTagModal from '../../components/inventory/FindByTagModal'
import {
  SpoolCustomFieldFilters,
  useSpoolCustomFilters,
  useCustomFieldDefinitions,
  effectiveDefinitions,
} from '../../components/inventory/CustomFieldsInputs'

export default function Spools() {
  const org = useOrg()
  const [params] = useSearchParams()
  const { data: createPrincipal } = useQuery<PurchasePrincipal | null>({ queryKey: ['auth', 'me'], enabled: false })
  if (params.get('view') === 'demand') {
    return <FilamentDemand orgId={org.orgId} audience={purchaseAudience(createPrincipal)} />
  }
  return <SpoolInventory org={org} createPrincipal={createPrincipal} />
}

function SpoolInventory({ org, createPrincipal }: { org: ReturnType<typeof useOrg>; createPrincipal?: PurchasePrincipal | null }) {
  const { t } = useTranslation()
  const queryClient = useQueryClient()
  const [searchParams, setSearchParams] = useSearchParams()
  const [view, setView] = useState('spools') // 'spools' | 'library'
  const [showCreateModal, setShowCreateModal] = useState(false)
  const [showSpoolmanImport, setShowSpoolmanImport] = useState(false)
  const [showFindByTag, setShowFindByTag] = useState(false)
  const createOwner = purchaseAudience(createPrincipal)
  const createInstance = useRef(0)
  const createOpen = useRef(false)
  useEffect(() => { createInstance.current += 1 }, [createOwner])
  const openCreate = () => { createInstance.current += 1; createOpen.current = true; setShowCreateModal(true) }
  const closeCreate = () => { createInstance.current += 1; createOpen.current = false; setShowCreateModal(false) }
  useNewItemShortcut('/spools', openCreate, view === 'spools' && canDo('spools.edit'))
  const currentCreate = (variables: { audience: string; instance: number }) =>
    createOpen.current && variables.instance === createInstance.current &&
    variables.audience === purchaseAudience(queryClient.getQueryData<PurchasePrincipal | null>(['auth', 'me']))
  const [loadingSpool, setLoadingSpool] = useState(null)
  const [usingSpool, setUsingSpool] = useState(null)
  const [editingSpool, setEditingSpool] = useState(null)
  const [dryingSpool, setDryingSpool] = useState(null)
  const highlighted = searchParams.get('highlight')
  const filter = searchParams.get('status') || (highlighted ? 'all' : 'active')
  const sortBy = searchParams.get('sort') || 'printer'
  const group = searchParams.get('group') || (sortBy === 'printer' ? 'printer' : 'none')
  const board = searchParams.get('view') === 'locations'
  const searchQuery = searchParams.get('q') || ''
  const { data: spoolCustomDefs = [] } = useCustomFieldDefinitions('spool', { org_id: org.orgId })

  const updateSearchParams = useCallback((updates: Record<string, string | string[]>) => {
    setSearchParams(prev => {
      const next = new URLSearchParams(prev)
      Object.entries(updates).forEach(([key, value]) => {
        if (Array.isArray(value)) {
          next.delete(key)
          for (const item of value) next.append(key, item)
        } else if (value && value !== '' && !(key === 'status' && value === 'active') && !(key === 'sort' && value === 'printer')) {
          next.set(key, value)
        } else {
          next.delete(key)
        }
      })
      return next
    }, { replace: true })
  }, [setSearchParams])

  const setFilter = useCallback((value) => {
    updateSearchParams({ status: value })
  }, [updateSearchParams])

  const setSortBy = useCallback((value) => {
    updateSearchParams({ sort: value })
  }, [updateSearchParams])

  const setSearchQuery = useCallback((value) => {
    updateSearchParams({ q: value })
  }, [updateSearchParams])

  const { data: allSpools } = useQuery({
    queryKey: ['spools', 'all', org.orgId],
    queryFn: () => spoolsApi.list({ status: undefined, org_id: org.orgId })
  })

  const scopes = new Set<number | null>((allSpools ?? []).map(spool => spool.org_id ?? null))
  const applicable = new Set([...scopes].flatMap(scope => effectiveDefinitions(spoolCustomDefs, scope)))
  const filterDefs = scopes.size ? spoolCustomDefs.filter(d => applicable.has(d)) : spoolCustomDefs
  const { custom, controls } = useSpoolCustomFilters(filterDefs, org.orgId)
  const remote = (allSpools?.length || 0) > 500
  const sort = { name: 'brand:asc,name:asc', material: 'material:asc', remaining: 'percent_remaining:asc', printer: 'id:asc' }[sortBy]
  const browse = readSpoolFilters(searchParams)
  const base = { status: filter === 'all' ? undefined : filter, org_id: org.orgId, ...(Object.keys(custom).length ? { custom } : {}) }
  const filters = { ...base, ...browse, q: searchQuery, sort }
  const { data: listed, isLoading } = useQuery({
    queryKey: ['spools', filter, org.orgId, ...(Object.keys(custom).length ? [custom] : []), ...(remote ? [filters] : [])],
    queryFn: () => spoolsApi.list(remote ? filters : base),
  })
  const { data: summary } = useQuery({
    queryKey: ['spools', 'groups', group, filters],
    queryFn: () => spoolsApi.groups(group, filters),
    enabled: !board && ['brand', 'material', 'storage_location'].includes(group),
  })
  const { data: locations } = useQuery({
    queryKey: ['spools', 'locations', org.orgId],
    queryFn: () => spoolsApi.locations(org.orgId), enabled: board,
  })
  const { data: filaments } = useQuery({
    queryKey: ['filaments'],
    queryFn: filamentApi.list
  })

  const matches = remote ? listed : listed && matchingSpools(listed, filters, filaments || [])
  const spools = highlighted ? matches?.filter(s => String(s.id) === highlighted) : matches

  const { data: printers } = useQuery({
    queryKey: ['printers'],
    queryFn: () => printersApi.list()
  })

  const { data: appConfig } = useQuery({
    queryKey: ['config'],
    queryFn: () => configApi.get(),
    enabled: canDo('spools.edit'),
  })
  const deliveries = useDeliverySummary(createOwner)
  const canImportSpoolman = canDo('spools.edit') && Boolean(appConfig?.spoolman_url)

  const createMutation = useMutation({
    mutationFn: ({ data }: { data: any; audience: string; instance: number }) => spoolsApi.create(data),
    retry: false,
    onSuccess: (_data, variables) => {
      if (!currentCreate(variables)) return
      queryClient.invalidateQueries({ queryKey: ['spools'] })
      closeCreate()
      toast.success(t('spools.created'))
    },
    onError: (err, variables) => { if (currentCreate(variables)) toast.error(requestMessage(err, t) || t('spools.create_failed')) }
  })

  const loadMutation = useMutation({
    mutationFn: spoolsApi.load,
    onSuccess: () => {
      queryClient.invalidateQueries({ queryKey: ['spools'] })
      queryClient.invalidateQueries({ queryKey: ['printers'] })
      setLoadingSpool(null)
      toast.success(t('spools.loaded'))
    },
    onError: (err) => toast.error(requestMessage(err, t) || t('spools.load_failed'))
  })

  const unloadMutation = useMutation({
    mutationFn: spoolsApi.unload,
    onSuccess: () => {
      queryClient.invalidateQueries({ queryKey: ['spools'] })
      queryClient.invalidateQueries({ queryKey: ['printers'] })
      toast.success(t('spools.unloaded'))
    },
    onError: (err) => toast.error(requestMessage(err, t) || t('spools.unload_failed'))
  })

  const useMutation2 = useMutation({
    mutationFn: spoolsApi.use,
    onSuccess: () => {
      queryClient.invalidateQueries({ queryKey: ['spools'] })
      setUsingSpool(null)
      toast.success(t('spools.recorded'))
    },
    onError: (err) => toast.error(requestMessage(err, t) || t('spools.record_failed'))
  })

  const sealMutation = useMutation({
    mutationFn: ({ id, sealed }: { id: number; sealed: boolean }) => spoolsApi.setSealed(id, sealed),
    onSuccess: () => queryClient.invalidateQueries({ queryKey: ['spools'] }),
    onError: err => toast.error(requestMessage(err, t) || t('spools.seal_failed'))
  })

  const archiveMutation = useMutation({
    mutationFn: spoolsApi.archive,
    onSuccess: () => {
      queryClient.invalidateQueries({ queryKey: ['spools'] })
      toast.success(t('spools.archived_notice'))
    },
    onError: (err) => toast.error(requestMessage(err, t) || t('spools.archive_failed'))
  })

  // Bulk selection
  const [selectedSpools, setSelectedSpools] = useState(new Set<number>())
  const [labelSpools, setLabelSpools] = useState<number[]>([])
  useEffect(() => { setSelectedSpools(new Set()); setLabelSpools([]) }, [filter, org.orgId])
  const toggleSpoolSelect = (id) => setSelectedSpools(prev => {
    const next = new Set(prev)
    next.has(id) ? next.delete(id) : next.add(id)
    return next
  })
  const toggleSelectAllSpools = (ids) => {
    setSelectedSpools(prev => prev.size === ids.length ? new Set() : new Set(ids))
  }
  const bulkSpoolAction = useMutation({
    mutationFn: ({ action }: { action: string }) => runBulkUpdate({
      item: 'spool', t, selected: selectedSpools, setSelected: setSelectedSpools,
      send: ids => bulkOps.spools(ids, action),
      nameOf: id => spools?.find(spool => spool.id === id)?.filament_name,
    }),
    onSuccess: () => { queryClient.invalidateQueries({ queryKey: ['spools'] }) },
    onError: (err: any) => toast.error(t('spools.bulk_error', { error: requestMessage(err, t) || t('common.unknown_error') })),
  })

  const [confirmAction, setConfirmAction] = useState(null)

  const handleUnload = (spool) => {
    setConfirmAction({
      title: t('spools.unload_title'),
      message: t('spools.unload_question', { brand: spool.filament_brand, name: spool.filament_name }),
      onConfirm: () => { unloadMutation.mutate({ id: spool.id }); setConfirmAction(null) }
    })
  }

  const handleEditSpool = async (data) => {
    try {
      await spoolsApi.update(data);
      queryClient.invalidateQueries({ queryKey: ["spools"] });
      setEditingSpool(null);
      toast.success(t('spools.updated'))
    } catch (err: any) {
      toast.error(requestMessage(err, t) || t('spools.update_failed'))
    }
  };

  const handleArchive = (spool) => {
    setConfirmAction({
      title: t('spools.archive_title'),
      message: t('spools.archive_question', { brand: spool.filament_brand, name: spool.filament_name }),
      onConfirm: () => { archiveMutation.mutate(spool.id); setConfirmAction(null) }
    })
  }

  // Summary stats
  const activeSpools = allSpools?.filter(s => s.status === 'active') || []
  // Low = below the spool's server-side threshold (is_low_stock) or under 20% remaining.
  const lowSpools = activeSpools.filter(s => s.is_low_stock === true || s.percent_remaining < 20)
  const loadedSpools = activeSpools.filter(s => s.location_printer_id)

  if (searchParams.get('view') === 'label-designer' && canDo('spools.edit')) {
    return <LabelDesigner key={`${createOwner}:${org.orgId}`} orgId={org.orgId} audience={createOwner} spools={allSpools || []} />
  }

  return (
    <RfidMatches orgId={org.orgId}><div className="p-4 md:p-6 [overflow-wrap:anywhere]">
      {labelSpools.length > 0 && (
        <Modal closeLabel={t('common.close')} isOpen onClose={() => setLabelSpools([])} title={t('spools.print_title')} size="md">
          <PrintLabelSheets key={`${createOwner}:${org.orgId}`} orgId={org.orgId} ids={labelSpools} audience={createOwner} />
        </Modal>
      )}
      {/* Header */}
      <PageHeader helpLabel={t('spools.help')} icon={Package} title={t('spools.title')} subtitle={t('spools.subtitle')}>
        {canDo('spools.edit') && <Link className="underline" to="/spools?view=label-designer">{t('spools.designer')}</Link>}
        {highlighted && <Link className="underline" to="/spools">{t('spools.show_all')}</Link>}
        <TabBar wrap
          variant="segment"
          tabs={[
            { value: 'spools', label: t('spools.title') },
            { value: 'library', label: t('spools.library'), icon: Beaker },
            { value: 'rfid', label: t('spools.opened'), icon: Package },
          ]}
          active={view}
          onChange={setView}
        />
        {view === 'spools' && (
          <Button variant="secondary" icon={Tag} onClick={() => setShowFindByTag(true)}>
            {t('spools.find')}
          </Button>
        )}
        {view === 'spools' && canImportSpoolman && (
          <Button variant="secondary" icon={Download} onClick={() => setShowSpoolmanImport(true)}>
            {t('spools.import')}
          </Button>
        )}
        {view === 'spools' && canDo('spools.edit') && (
          <Button icon={Plus} onClick={openCreate}>
            {t('spools.add')}
          </Button>
        )}
      </PageHeader>

      {/* Filament Library View */}
      {view !== 'spools' && createPrincipal?.role === 'admin' && <InventoryConflicts key={createOwner} audience={createOwner} />}
      {view === 'library' && <FilamentLibraryView />}
      {view === 'rfid' && <RfidOnboarding />}

      {/* Spools View */}
      {view === 'spools' && (
        <>
          {/* Search */}
          <div className="mb-4 md:mb-6">
            <SearchInput clearLabel={t('common.clear_search')}
              value={searchQuery}
              onChange={(e) => setSearchQuery(e.target.value)}
              placeholder={t('spools.search')}
            />
          </div>

          <SpoolFilters spools={allSpools || []} params={searchParams} set={(k, v) => updateSearchParams(k === 'color' && !v ? { color: '', color_distance: '' } : { [k]: v })} />
          <SpoolCustomFieldFilters {...controls} />

          {/* Filter tabs + Sort controls */}
          <div className="flex flex-col sm:flex-row sm:flex-wrap sm:items-center gap-3 sm:gap-4 mb-4 md:mb-6">
            <TabBar wrap
              tabs={[
                { value: 'active', label: t('spools.active') },
                { value: 'empty', label: t('spools.empty') },
                { value: 'archived', label: t('spools.archived') },
                { value: 'all', label: t('spools.all') },
              ]}
              active={filter}
              onChange={setFilter}
            />

            <div className="flex flex-wrap gap-3 items-center sm:ml-auto">
              <span className="text-xs md:text-sm text-[var(--brand-text-muted)]">{t('spools.sort')}</span>
              <select aria-label={t('spools.sort_label')}
                value={sortBy}
                onChange={(e) => setSortBy(e.target.value)}
                className="bg-[var(--brand-input-bg)] border border-[var(--brand-card-border)] rounded-md px-2 md:px-3 py-1 md:py-1.5 text-xs md:text-sm text-[var(--brand-text-secondary)]"
              >
                <option value="printer">{t('spools.printer_slot')}</option>
                <option value="name">{t('common.name')}</option>
                <option value="remaining">{t('spools.percent')}</option>
                <option value="material">{t('spools.material')}</option>
              </select>
              <label className="text-sm">{t('spools.group')} <select value={group} onChange={e => updateSearchParams({ group: e.target.value, view: '' })}>
                <option value="printer">{t('common.printer')}</option><option value="material">{t('spools.material')}</option>
                <option value="brand">{t('spools.brand')}</option><option value="storage_location">{t('spools.location')}</option>
                <option value="none">{t('common.none')}</option>
              </select></label>
              <Button variant="secondary" aria-pressed={board} onClick={() => updateSearchParams({ view: board ? '' : 'locations' })}>{t('spools.by_location')}</Button>
              {/* A highlighted spool is one row picked out of the list, not a filter the server knows. */}
              {!highlighted && <InventoryExport what="spools" run={format => spoolsApi.exportList(filters, format)} />}
            </div>
          </div>

          {createPrincipal?.role === 'admin' && <InventoryConflicts key={createOwner} audience={createOwner} />}
          {/* Stats */}
          <div className="grid grid-cols-2 md:grid-cols-5 gap-4 mb-4 md:mb-6">
            <StatCard label={t('spools.total')} value={allSpools?.length ?? '…'} icon={Package} />
            <StatCard label={t('spools.active_total')} value={activeSpools.length} icon={Package} />
            <StatCard label={t('spools.loaded_total')} value={loadedSpools.length} color="blue" />
            <StatCard label={t('spools.low_total')} value={lowSpools.length} color="amber" />
            <StatCard
              label={t('spools.filament_total')}
              value={`${activeSpools.reduce((sum, s) => sum + (s.remaining_weight_g || 0), 0).toFixed(0)}g`}
            />
          </div>

          <Link className="inline-block mb-2 underline" to="/spools?view=demand">{t('spools.demand')}</Link>
          <StockReliability inventory={activeSpools} key={`${createOwner}:${org.orgId}`} orgId={org.orgId} />
          <SpoolmanLinkConflicts />
          {/* Low warning */}
          {lowSpools.length > 0 && (
            <button
              onClick={() => updateSearchParams({ status: 'active', sort: 'remaining' })}
              className="mb-4 md:mb-6 p-3 md:p-4 bg-yellow-500/10 border border-yellow-500/30 rounded-md flex items-center gap-3 w-full text-left hover:bg-yellow-500/20 transition-colors"
            >
              <AlertTriangle className="text-yellow-500 shrink-0" size={20} />
              <span className="text-yellow-200 text-sm md:text-base">
                {t('spools.running_low', { count: lowSpools.length })}
              </span>
            </button>
          )}

          {selectedSpools.size > 0 && canDo('spools.edit') && (
            <div className="flex flex-wrap items-center gap-3 mb-4 p-3 bg-[var(--brand-primary)]/10 border border-[var(--brand-primary)]/30 rounded-md">
              <span className="text-sm text-[var(--brand-text-secondary)]">{t('spools.selected', { count: selectedSpools.size })}</span>
              <Button variant="secondary" size="sm" onClick={() => setLabelSpools([...selectedSpools].sort((a, b) => a - b))}>{t('spools.print')}</Button>
              <Button variant="warning" size="sm" disabled={bulkSpoolAction.isPending} onClick={() => bulkSpoolAction.mutate({ action: 'archive' })}>{t('spools.archive')}</Button>
              <Button variant="success" size="sm" disabled={bulkSpoolAction.isPending} onClick={() => bulkSpoolAction.mutate({ action: 'activate' })}>{t('spools.activate')}</Button>
              <Button variant="danger" size="sm" disabled={bulkSpoolAction.isPending} onClick={() => setConfirmAction({ deleting: true, title: t('spools.delete_title'), message: t('spools.delete', { count: selectedSpools.size }), onConfirm: () => { bulkSpoolAction.mutate({ action: 'delete' }); setConfirmAction(null) } })}>{t('common.delete')}</Button>
              <Button variant="secondary" size="sm" onClick={() => setSelectedSpools(new Set())}>{t('common.clear')}</Button>
            </div>
          )}
          {canDo('spools.edit') && spools?.length > 0 && (
            <div className="flex items-center gap-2 mb-3">
              <label className="flex items-center gap-1.5 text-xs text-[var(--brand-text-muted)] cursor-pointer">
                <input type="checkbox" checked={selectedSpools.size === spools.length && spools.length > 0} onChange={() => toggleSelectAllSpools(spools.map(s => s.id))} className="rounded border-[var(--brand-card-border)]" />
                {t('common.select_all')}
              </label>
            </div>
          )}

          {isLoading && <PageState kind="loading" className="text-center text-[var(--brand-text-muted)] py-12">{t('spools.loading')}</PageState>}
          {!isLoading && spools?.length === 0 && (
            <EmptyState
              icon={Package}
              title={t('spools.none')}
              description={t('spools.first')}
            >
              {canDo('spools.edit') && (
                <Button icon={Plus} onClick={() => setShowCreateModal(true)}>{t('spools.add')}</Button>
              )}
            </EmptyState>
          )}
          {!isLoading && spools?.length > 0 && (
            <SpoolGrid
              deliveryCounts={deliveries.data?.spools}
              spools={spools}
              printers={printers}
              sortBy={remote && sortBy !== 'printer' ? '' : sortBy}
              groupByPrinter={group === 'printer'}
              group={group}
              summary={summary}
              board={board}
              locations={locations?.map(location => location.name) || []}
              onMove={async (id, storage_location) => {
                try {
                  await spoolsApi.update({ id, storage_location, if_unloaded: true })
                  queryClient.invalidateQueries({ queryKey: ['spools'] })
                } catch (error) { toast.error(requestMessage(error, t) || t('spools.move_failed')) }
              }}
              searchQuery=""
              selectedSpools={selectedSpools}
              onToggleSelect={toggleSpoolSelect}
              onLoad={setLoadingSpool}
              onUnload={handleUnload}
              onUse={(spool) => { useMutation2.reset(); setUsingSpool(spool) }}
              onSetSealed={sealMutation.mutate}
              onArchive={handleArchive}
              onEdit={setEditingSpool}
              onDry={setDryingSpool}
              customFieldDefs={spoolCustomDefs}
            />
          )}
        </>
      )}

      {/* Spool Modals */}
      {showCreateModal && (
        <CreateSpoolModal
          filaments={filaments}
          onClose={closeCreate}
          pending={createMutation.isPending && createMutation.variables?.audience === createOwner && createMutation.variables?.instance === createInstance.current}
          onCreate={(data, audience) => {
            if (audience !== purchaseAudience(queryClient.getQueryData<PurchasePrincipal | null>(['auth', 'me'])) || !createOpen.current) return
            createMutation.mutate({ data, audience, instance: createInstance.current })
          }}
        />
      )}

      {loadingSpool && (
        <LoadSpoolModal
          spool={loadingSpool}
          printers={printers}
          onClose={() => setLoadingSpool(null)}
          onLoad={loadMutation.mutate}
        />
      )}

      {showSpoolmanImport && (
        <SpoolmanImportModal
          onClose={() => setShowSpoolmanImport(false)}
          onImported={() => {
            queryClient.invalidateQueries({ queryKey: ['spools'] })
            queryClient.invalidateQueries({ queryKey: ['filaments'] })
          }}
        />
      )}

      {showFindByTag && (
        <FindByTagModal
          isOpen={showFindByTag}
          onClose={() => setShowFindByTag(false)}
          spoolsList={allSpools || spools || []}
          orgId={org.orgId}
          onOpenSpool={(spool) => {
            setShowFindByTag(false)
            setEditingSpool(spool)
          }}
        />
      )}

      {usingSpool && (
        <UseSpoolModal
          spool={usingSpool}
          error={requestMessage(useMutation2.error, t) || null}
          onClose={() => { useMutation2.reset(); setUsingSpool(null) }}
          onUse={useMutation2.mutate}
        />
      )}
      {editingSpool && (
        <EditSpoolModal
          spool={editingSpool}
          filaments={filaments || []}
          onClose={() => setEditingSpool(null)}
          onSave={handleEditSpool}
        />
      )}
      {dryingSpool && (
        <DryingModal
          spool={dryingSpool}
          onClose={() => setDryingSpool(null)}
          onSubmit={async (data) => {
            try {
              const { id, ...rest } = data
              await spoolsApi.logDrying(id, rest)
              toast.success(t('spools.dried'))
              setDryingSpool(null)
            } catch (err: any) {
              toast.error(requestMessage(err, t) || t('spools.dry_failed'))
            }
          }}
        />
      )}
      <ConfirmModal
        open={!!confirmAction}
        title={confirmAction?.title || ''}
        message={confirmAction?.message || ''}
        cancelText={t('common.cancel')}
        confirmText={confirmAction?.deleting ? t('common.delete') : t('common.confirm')}
        onConfirm={() => confirmAction?.onConfirm()}
        onCancel={() => setConfirmAction(null)}
      />
    </div></RfidMatches>
  )
}
