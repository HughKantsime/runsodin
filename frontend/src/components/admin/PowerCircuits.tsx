import { useState } from 'react'
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { useLicense } from '../../LicenseContext'
import type { ApiError } from '../../api/client'
import { powerCircuits, type Circuit, type CircuitInput } from '../../api/powerCircuits'
import { printers } from '../../api/printers'
import { useTranslation } from '../../contexts/I18nContext'
import { requestMessage } from '../../i18n/requestError'
import ConfirmModal from '../shared/ConfirmModal'
import { Button, Card, Input, Modal } from '../ui'

const queryKey = ['power-circuits']

function useCircuits() {
  const licensed = useLicense().hasFeature('power_circuits')
  const query = useQuery({ queryKey, queryFn: powerCircuits.list, enabled: licensed, refetchInterval: 60000 })
  return { licensed, ...query }
}

export function PrinterCircuit({ printerId }: { printerId: number }) {
  const { t } = useTranslation()
  const { licensed, data } = useCircuits()
  if (!licensed) return null
  for (const circuit of data ?? []) {
    const printer = circuit.printers.find(p => p.printer_id === printerId)
    if (printer) return <p className="my-3 break-words text-sm">
      {t('circuits.detail', { name: circuit.name, watts: printer.print_watts })}
    </p>
  }
  return null
}

type FieldError = { field?: string; printer_id?: number; printer?: string; circuit?: string; code?: string }

function Editor({ circuit, list, close, saved }: {
  circuit: Circuit | null; list: Circuit[]; close: () => void; saved: () => Promise<void>
}) {
  const { t } = useTranslation()
  const options = useQuery({ queryKey: ['printers', 'power-circuits'], queryFn: () => printers.list() })
  const [name, setName] = useState(circuit?.name ?? '')
  const [limit, setLimit] = useState(String(circuit?.limit_watts ?? ''))
  const [watts, setWatts] = useState<Record<number, string>>(() =>
    Object.fromEntries((circuit?.printers ?? []).map(p => [p.printer_id, String(p.print_watts)])))
  const save = useMutation({
    mutationFn: (value: CircuitInput) => circuit ? powerCircuits.edit(circuit.id, value) : powerCircuits.add(value),
    onSuccess: saved, retry: false,
  })
  const error = save.error as ApiError | null
  const detail = error?.status === 422 ? error.detail as FieldError | undefined : undefined
  const available = new Set(options.data?.map(p => p.id))
  const selectedPrinters = Object.entries(watts).filter(([id]) => available.has(Number(id)))
  const missing = options.isSuccess && selectedPrinters.length < Object.keys(watts).length
  function validationMessage() {
    switch (detail?.code) {
      case 'duplicate': return t('circuits.duplicate')
      case 'name_range': return t('circuits.name_range')
      case 'limit_range': return t('circuits.limit_range')
      case 'draw_range': return t('circuits.draw_range')
      case 'occupied': return t('circuits.occupied', { printer: detail.printer!, name: detail.circuit! })
      case 'exceeds': return t('circuits.exceeds', { printer: detail.printer! })
      case 'printers_invalid':
      case 'printer_twice':
      case 'printer_missing':
      case 'list_changed': return t('circuits.check_printers')
    }
  }
  const message = validationMessage()
  const field = detail?.field
  const id = detail?.printer_id
  const inline = message && ((id === undefined && (field === 'name' || field === 'limit_watts')) ||
    (field === 'print_watts' && id !== undefined && available.has(id) && watts[id] !== undefined))
  function fieldError(key: string, printerId?: number) {
    if (inline && field === key && id === printerId) return message
  }
  const occupied = new Map<number, string>()
  for (const other of list) {
    if (other.id !== circuit?.id) for (const p of other.printers) occupied.set(p.printer_id, other.name)
  }
  const pending = save.isPending || save.isSuccess
  return <Modal isOpen onClose={() => { if (!save.isPending) close() }} title={circuit ? t('circuits.edit') : t('circuits.add')}>
    <form className="min-w-0 space-y-4 break-words" onChange={() => { if (error) save.reset() }} onSubmit={event => {
      event.preventDefault()
      save.mutate({ name, limit_watts: Number(limit), printers: selectedPrinters.map(([id, value]) =>
        ({ printer_id: Number(id), print_watts: Number(value) })) })
    }}>
      <fieldset disabled={pending} className="min-w-0 space-y-3">
        <Input label={t('common.name')} required maxLength={80} value={name} error={fieldError('name')}
          onChange={e => setName(e.target.value)} />
        <Input label={t('circuits.limit')} type="number" min={100} max={100000} required value={limit}
          error={fieldError('limit_watts')} onChange={e => setLimit(e.target.value)} />
        <fieldset className="min-w-0 space-y-3">
          <legend className="font-semibold">{t('circuits.printers')}</legend>
          {options.isError && <p role="alert">{requestMessage(options.error, t)} <Button type="button"
            onClick={() => options.refetch()}>{t('common.retry')}</Button></p>}
          {options.isLoading && <p role="status">{t('common.loading')}</p>}
          {missing && <p role="status">{t('circuits.removed')}</p>}
          {options.data?.map(p => {
            const other = occupied.get(p.id)
            const selected = watts[p.id] !== undefined
            return <div key={p.id} className="grid min-w-0 items-center gap-2 sm:grid-cols-2">
              <label className="flex min-w-0 items-center gap-2">
                <input type="checkbox" disabled={!!other && !selected} checked={selected} onChange={event => {
                  const next = { ...watts }
                  if (event.target.checked) next[p.id] = ''
                  else delete next[p.id]
                  setWatts(next)
                }} />
                <span className="min-w-0">{other ? t('circuits.on', { printer: p.name, name: other }) : p.name}</span>
              </label>
              {selected && <Input type="number" wrapperClassName="min-w-0" required min={10} max={10000}
                label={t('circuits.draw', { printer: p.name })} error={fieldError('print_watts', p.id)}
                value={watts[p.id]} onChange={e => setWatts({ ...watts, [p.id]: e.target.value })} />}
            </div>
          })}
        </fieldset>
      </fieldset>
      {error && !inline && <p role="alert">{message || requestMessage(error, t) || t('circuits.check_printers')}</p>}
      {save.isSuccess && <p role="alert">{t('circuits.refresh_failed')} <Button type="button"
        onClick={saved}>{t('common.retry')}</Button></p>}
      <div className="flex flex-wrap justify-end gap-2">
        <Button type="button" variant="secondary" disabled={save.isPending} onClick={close}>{t('common.cancel')}</Button>
        <Button type="submit" loading={save.isPending} disabled={pending || !options.isSuccess}>{t('common.save')}</Button>
      </div>
    </form>
  </Modal>
}

export default function PowerCircuits({ canEdit }: { canEdit: boolean }) {
  const { t } = useTranslation()
  const client = useQueryClient()
  const query = useCircuits()
  const [editing, setEditing] = useState<Circuit | null | undefined>()
  const [removing, setRemoving] = useState<Circuit>()
  async function saved() {
    for (const key of [['jobs'], ['job'], ['timeline'], ['next-suggestion']]) {
      void client.invalidateQueries({ queryKey: key })
    }
    const refreshed = await query.refetch()
    if (refreshed.isSuccess) {
      setEditing(undefined)
      setRemoving(undefined)
    }
  }
  const remove = useMutation({ mutationFn: powerCircuits.remove, onSuccess: saved, retry: false })
  if (!query.licensed) return null
  return <Card className="mb-4 min-w-0 space-y-3 break-words text-sm md:mb-6">
    <h2 className="font-display text-lg font-semibold">{t('circuits.title')}</h2>
    <p className="text-[var(--brand-text-secondary)]">{t('circuits.help')}</p>
    {query.isError && <p role="alert">{requestMessage(query.error, t)} <Button type="button"
      onClick={() => query.refetch()}>{t('common.retry')}</Button></p>}
    {query.isLoading && <p role="status">{t('common.loading')}</p>}
    {query.data?.map(circuit => <div key={circuit.id}
      className="flex flex-col gap-3 border-t border-[var(--brand-card-border)] pt-3 sm:flex-row sm:items-center sm:justify-between">
      <div className="min-w-0">
        <h3 className="font-semibold">{circuit.name}</h3>
        <p>{t('circuits.load', { load: circuit.load_now_watts, limit: circuit.limit_watts })}</p>
        <ul className="text-[var(--brand-text-secondary)]">
          {circuit.printers.map(p => <li key={p.printer_id}>{t('circuits.member', { printer: p.name, watts: p.print_watts })}</li>)}
        </ul>
      </div>
      {canEdit && !query.isError && <div className="flex flex-wrap gap-2">
        <Button type="button" size="sm" variant="secondary" aria-label={t('circuits.edit_named', { name: circuit.name })}
          onClick={() => setEditing(circuit)}>{t('common.edit')}</Button>
        <Button type="button" size="sm" variant="danger" aria-label={t('circuits.delete_named', { name: circuit.name })}
          onClick={() => { remove.reset(); setRemoving(circuit) }}>{t('common.delete')}</Button>
      </div>}
    </div>)}
    {canEdit && query.data && <>
      {!query.isError && <Button type="button" onClick={() => setEditing(null)}>{t('circuits.add')}</Button>}
      {editing !== undefined && <Editor circuit={editing} list={query.data} close={() => setEditing(undefined)} saved={saved} />}
      {removing && <ConfirmModal open title={t('circuits.delete_named', { name: removing.name })}
        message={t('circuits.confirm')} confirmText={remove.isSuccess ? t('common.retry') : t('common.delete')} pending={remove.isPending}
        onConfirm={() => remove.isSuccess ? saved() : remove.mutate(removing.id)} onCancel={() => setRemoving(undefined)}>
        {remove.isSuccess && <p role="alert">{t('circuits.refresh_failed')}</p>}
        {remove.error && <p role="alert">{requestMessage(remove.error, t)}</p>}
      </ConfirmModal>}
    </>}
  </Card>
}
