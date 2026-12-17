import { requestMessage } from '../../i18n/requestError'
import { useTranslation } from '../../contexts/I18nContext'
import { createContext, useContext, useMemo, type ReactNode } from 'react'
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { spools, type RfidRoll } from '../../api/inventory'
import { canDo, getCurrentUser } from '../../permissions'

const Matches = createContext<ReadonlyMap<number, RfidRoll>>(new Map())

export function RfidMatches({ orgId, children }: { orgId?: number | null; children: ReactNode }) {
  const { data } = useQuery({
    queryKey: ['rfid-onboarding', orgId], queryFn: () => spools.rfidOnboarding(orgId),
  })
  const byId = useMemo(() => new Map(data?.map(roll => [roll.spool_id, roll] as const)), [data])
  return <Matches.Provider value={byId}>{children}</Matches.Provider>
}

export function SpoolMatchNotice({ spool, onResolved }: {
  spool: { id: number; org_write_allowed?: boolean }; onResolved?: () => void
}) {
  const roll = useContext(Matches).get(spool.id)
  return roll && <RfidMatchNotice roll={roll} writable={spool.org_write_allowed} onResolved={onResolved} />
}

export function RfidMatchNotice({ roll, writable = true, onResolved }: {
  roll: RfidRoll; writable?: boolean; onResolved?: () => void
}) {
  const { t } = useTranslation()
  const client = useQueryClient()
  const correct = useMutation({
    mutationFn: async (choice: { target: number } | { binding: number }) => {
      if ('binding' in choice) await spools.undoRfidBinding(roll.spool_id, choice.binding)
      else await spools.mergeRfidRoll(roll.spool_id, choice.target)
    },
    onSuccess: () => {
      for (const key of ['rfid-onboarding', 'spools', 'printers', 'filament-slots']) {
        client.invalidateQueries({ queryKey: [key] })
      }
      onResolved?.()
    },
  })
  const canEdit = writable && roll.org_write_allowed !== false && canDo('spools.edit') &&
    ['admin', 'operator'].includes(getCurrentUser()?.role || '')
  const rowClass = canEdit ? 'mb-2 flex flex-wrap items-center gap-2' : undefined
  const action = (label: string, click: () => void) => canEdit &&
    <button type="button" className="min-h-11 min-w-11 max-w-full whitespace-normal text-left underline" disabled={correct.isPending}
      onClick={click}>{label}</button>

  return <>
    {roll.possible_duplicate_spool_ids?.map(id =>
      <p key={id} className={rowClass}>{t('rfid.sealed', { id })}
        {action(t('rfid.confirm', { id }), () => correct.mutate({ target: id }))}</p>)}
    {roll.possible_opened_spool_ids?.map(id =>
      <p key={id} className={rowClass}>{t('rfid.duplicate', { id })}
        {action(t('rfid.merge', { id }), () => correct.mutate({ target: id }))}</p>)}
    {roll.bound_event_id != null && <p className={rowClass}>{t('rfid.matched', { id: roll.spool_id })}
      {action(t('rfid.undo'), () => correct.mutate({ binding: roll.bound_event_id! }))}</p>}
    {correct.isError && <p role="alert">{requestMessage(correct.error, t) || t('spools.seal_failed')}</p>}
  </>
}
