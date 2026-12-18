import StockSection from './StockSection'
import { requestMessage } from '../../i18n/requestError'
import { useTranslation } from '../../contexts/I18nContext'
import { useFoundry } from '../../hooks/themePreferences'
import SlotTile from '../foundry/SlotTile'
import { useState } from 'react'
import { useQuery, useQueryClient } from '@tanstack/react-query'
import { fetchAPI } from '../../api/client'
import { Button, Card } from '../ui'

type Report = {
  duplicates: Array<{ spool_id: number; filament_slot_ids: number[] }>
  contradictions: Array<{ spool_id: number; filament_slot_id: number | null; direction: string }>
  slots: Array<{ id: number; printer_id: number; slot_number: number }>
}

export default function InventoryConflicts({ audience }: { audience: string }) {
  const { t } = useTranslation()
  const foundry = useFoundry()
  const queryClient = useQueryClient()
  const query = useQuery({ queryKey: ['inventory-conflicts', audience], queryFn: () => fetchAPI<Report>('/inventory/conflicts') })
  const [choices, setChoices] = useState<Record<number, string>>({})
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState('')
  const ids = [...new Set([...(query.data?.duplicates || []), ...(query.data?.contradictions || [])].map(row => row.spool_id))]
  // Nothing to resolve (the usual case): the Spools page starts with spools, not an empty warning box.
  if (!query.isLoading && !query.error && !error && !ids.length) return null
  return <StockSection section="slots" title={query.isError ? t('stock.unresolved') : t('stock.resolve')} count={query.data ? ids.length : undefined}>
    <Card>
    <h2 className="text-lg font-semibold">{t('stock.resolve')}</h2>
    <p className="text-sm">{t('stock.choose')}</p>
    {(error || query.error) && <p role="alert">{error || requestMessage(query.error, t)}</p>}
    {query.isLoading ? <p>{t('stock.conflicts_loading')}</p> : !ids.length && !query.error ? <p>{t('stock.no_conflicts')}</p> : ids.map(id => <div key={id} className="my-3 flex flex-wrap gap-2 items-center">
      <span>{query.data?.duplicates.some(r => r.spool_id === id) ? t('stock.multiple', { id }) : t('stock.contradiction', { id })}</span>
      {foundry ? <div className="f-slots" role="group" aria-label={t('stock.true_slot', { id })}>
        <button type="button" aria-pressed={choices[id] === 'clear'} onClick={() => setChoices({ ...choices, [id]: 'clear' })}>{t('stock.clear')}</button>
        {query.data?.slots.map(slot => <button type="button" className="f-slot-button" key={slot.id} aria-pressed={choices[id] === String(slot.id)} onClick={() => setChoices({ ...choices, [id]: String(slot.id) })}>
          <SlotTile slot={slot} label={t('stock.slot', { printer: slot.printer_id, slot: slot.slot_number })} />
        </button>)}
      </div> : ( <select className="max-w-full" aria-label={t('stock.true_slot', { id })} value={choices[id] ?? ''} onChange={e => setChoices({ ...choices, [id]: e.target.value })}>
        <option value="">{t('stock.resolution')}</option><option value="clear">{t('stock.clear')}</option>
        {query.data?.slots.map(s => <option key={s.id} value={s.id}>{t('stock.option', { printer: s.printer_id, slot: s.slot_number, id: s.id })}</option>)}
      </select>)}
      <Button disabled={!choices[id] || busy} onClick={async () => {
        setBusy(true)
        try {
          await fetchAPI('/inventory/conflicts/resolve', { method: 'POST', body: JSON.stringify({ spool_id: id, slot_id: choices[id] === 'clear' ? null : Number(choices[id]) }) })
          setError('')
          await queryClient.invalidateQueries({ queryKey: ['inventory-conflicts'] })
          await queryClient.invalidateQueries({ queryKey: ['spools'] })
        } catch (e) { setError(e instanceof Error ? requestMessage(e, t) : t('stock.unresolved')) }
        finally { setBusy(false) }
      }}>{t('stock.apply')}</Button>
    </div>)}
    </Card>
  </StockSection>
}
