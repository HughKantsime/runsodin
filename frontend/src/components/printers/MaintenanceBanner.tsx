import { requestMessage } from '../../i18n/requestError'
import { useTranslation } from '../../contexts/I18nContext'
import { useState } from 'react'
import { useQuery, useMutation, useQueryClient } from '@tanstack/react-query'
import { printerMaintenance, type MaintenanceState } from '../../api/printerMaintenance'
import { Button } from '../ui'
import { parseServerDate } from '../../utils/shared'

export default function MaintenanceBanner({ printerId, editable = false, maintenance }: { printerId: number; editable?: boolean; maintenance?: MaintenanceState | null }) {
  const { t, formatLocale } = useTranslation()
  const client = useQueryClient()
  const principal = client.getQueryData<{ role: string }>(['auth', 'me'])
  const query = useQuery({ queryKey: ['printer-maintenance', printerId], queryFn: () => printerMaintenance.get(printerId), enabled: maintenance === undefined, refetchInterval: maintenance === undefined ? 30000 : false })
  const current = maintenance === undefined ? query.data : maintenance
  const [editing, setEditing] = useState(false), [state, setState] = useState<MaintenanceState['state']>('ok'), [note, setNote] = useState('')
  const save = useMutation({ mutationFn: () => printerMaintenance.set(printerId, { state, note }), retry: false,
    onSuccess: result => { client.setQueryData(['printer-maintenance', printerId], result); client.invalidateQueries({ queryKey: ['next-suggestion', printerId] }); client.invalidateQueries({ queryKey: ['printers'] }); setEditing(false) } })
  return <div className="space-y-2 text-sm break-words">
    {maintenance === undefined && query.isError && <p role="alert">{t('maintenance.unavailable')} <button onClick={() => query.refetch()}>{t('common.retry')}</button></p>}
    {current && current.state !== 'ok' && <div role="status" className="border border-amber-500 rounded p-3">
      <strong>{current.state === 'hold' ? t('maintenance.blocked') : current.state === 'warn' ? t('maintenance.warning') : current.state}</strong>
      <p>{current.note}</p><p className="text-xs">{t('maintenance.by', { name: current.set_by_name || current.set_by || t('common.admin') })}{current.set_at ? ` · ${parseServerDate(current.set_at).toLocaleString(formatLocale)}` : ''}</p>
    </div>}
    {editable && principal?.role === 'admin' && current && <Button onClick={() => { setState(current!.state); setNote(current!.note); setEditing(true); save.reset() }}>{t('maintenance.set')}</Button>}
    {editing && <form className="space-y-2" onSubmit={e => { e.preventDefault(); save.mutate() }}>
      <label>{t('maintenance.state')}<select className="max-w-full" aria-label={t('maintenance.state')} value={state} disabled={save.isPending} onChange={e => setState(e.target.value as MaintenanceState['state'])}><option value="ok">{t('maintenance.clear')}</option><option value="warn">{t('maintenance.allow')}</option><option value="hold">{t('maintenance.hold')}</option></select></label>
      <label>{t('maintenance.note')}<textarea aria-label={t('maintenance.note')} maxLength={1000} required={state !== 'ok'} value={note} disabled={save.isPending} onChange={e => setNote(e.target.value)} /></label>
      {save.isError && <p role="alert">{requestMessage(save.error, t)}</p>}
      <Button type="submit" disabled={save.isPending || (state !== 'ok' && !note.trim())}>{t('maintenance.save')}</Button>
      <Button type="button" disabled={save.isPending} onClick={() => setEditing(false)}>{t('common.cancel')}</Button>
    </form>}
  </div>
}
