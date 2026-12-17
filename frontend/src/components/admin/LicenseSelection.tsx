import { useTranslation } from '../../contexts/I18nContext'
import type { Translate } from '../../i18n/translate'
import { useRef, useState } from 'react'
import { ArrowDown, ArrowUp } from 'lucide-react'
import { useQuery } from '@tanstack/react-query'
import { printers, users } from '../../api'
import type { ApiError } from '../../api/client'
import { licenseSelection, type Selection } from '../../api/licenseSelection'
import { isActivePrintState } from '../../utils/shared'
import { Button, Card } from '../ui'

type Choice = { id: number; name: string; printing?: boolean; finishing?: boolean; recovery?: boolean }

function confirmRemoval(row: Choice, t: Translate) {
  return window.confirm(t('licenseSelection.remove_name_from_the_selection_its_current', { name: row.name }))
}

async function loadChoices() {
  // Selection is restricted to interactive sessions. Wait for that check before loading any names.
  const policy = await licenseSelection.get()
  if (!policy?.rollout_enabled || !policy.enforcing) return null
  const [fleet, accounts] = await Promise.all([printers.list(true), users.list()])
  return {
    policy: { revision: policy.revision, allowance: policy.allowance, printers: policy.printers, users: policy.users },
    printers: fleet.map(p => ({
      id: p.id, name: p.name, printing: isActivePrintState(p) || isActivePrintState(p.gcode_state),
      finishing: ['observed', 'admitted', 'pending'].includes(policy.exempt_attempts[p.id]?.kind),
    })),
    users: accounts.filter(u => u.is_active).map(u => ({
      id: u.id, name: u.username, recovery: u.id === policy.recovery_user_id,
    })),
  }
}

function Choices({ title, rows, selected, limit, change }: {
  title: string; rows: Choice[]; selected: number[]; limit: number; change: (ids: number[], confirmedId?: number) => void
}) {
  const { t } = useTranslation()
  const positions = new Map(selected.map((id, index) => [id, index]))
  const ordered = [...rows].sort((a, b) => (positions.get(a.id) ?? limit) - (positions.get(b.id) ?? limit))
  return (
    <fieldset className="min-w-0">
      <legend className="font-semibold">{t('licenseSelection.title_selected_of_limit_chosen', { title, selected: selected.length, limit })}</legend>
      <ul className="divide-y divide-[var(--brand-card-border)]">
        {ordered.map(row => {
          const index = positions.get(row.id)
          const chosen = index !== undefined
          const toggle = () => {
            const needsConfirmation = chosen && row.printing
            if (needsConfirmation && !confirmRemoval(row, t)) return
            change(chosen ? selected.filter(id => id !== row.id) : [...selected, row.id], needsConfirmation ? row.id : undefined)
          }
          const move = (offset: number) => {
            if (index === undefined) return
            const next = [...selected]
            next.splice(index, 1)
            next.splice(index + offset, 0, row.id)
            change(next)
          }
          return (
            <li key={row.id} className="flex items-center gap-1 py-1">
              <label className="flex min-h-11 min-w-0 flex-1 items-center gap-2">
                <input type="checkbox" checked={chosen} onChange={toggle}
                  disabled={row.recovery || (!chosen && selected.length >= limit)} />
                <span className="min-w-0 [overflow-wrap:anywhere]">{row.name}
                  {row.recovery && <span className="block text-sm">{t('licenseSelection.recovery_administrator')}</span>}
                  {row.finishing && <span className="block text-sm">{t('licenseSelection.finishing_current_print')}</span>}
                </span>
              </label>
              {chosen && selected.length > 1 && <>
                <Button type="button" variant="secondary" className="min-h-11 min-w-11" icon={ArrowUp}
                  aria-label={t('licenseSelection.move_name_up', { name: row.name })} disabled={index === 0} onClick={() => move(-1)} />
                <Button type="button" variant="secondary" className="min-h-11 min-w-11" icon={ArrowDown}
                  aria-label={t('licenseSelection.move_name_down', { name: row.name })} disabled={index === selected.length - 1} onClick={() => move(1)} />
              </>}
            </li>
          )
        })}
      </ul>
    </fieldset>
  )
}

type Roster = NonNullable<Awaited<ReturnType<typeof loadChoices>>>

export function SelectionForm({ roster, reload }: { roster: Roster; reload: (message: string) => void }) {
  const { t } = useTranslation()
  const { policy } = roster
  const [draft, setDraft] = useState<Pick<Selection, 'printers' | 'users'>>(policy)
  const confirmedRemovals = useRef(new Set<number>())
  const [saving, setSaving] = useState(false)
  const [error, setError] = useState('')
  // The server fills empty places by ID. Require an explicit replacement instead.
  const limit = (kind: 'printers' | 'users') => Math.min(policy.allowance[kind] ?? Infinity, roster[kind].length)
  const complete = draft.printers.length === limit('printers') && draft.users.length === limit('users')
  const save = async () => {
    setSaving(true)
    setError('')
    const removed = roster.printers.filter(p => policy.printers.includes(p.id) && !draft.printers.includes(p.id))
    while (true) {
      const confirmed = removed.filter(p => confirmedRemovals.current.has(p.id)).map(p => p.id)
      try {
        await licenseSelection.save(draft.printers, draft.users, policy.revision, confirmed.length ? confirmed : undefined)
        reload(t('licenseSelection.your_choices_were_saved'))
        return
      } catch (e) {
        const failure = e as ApiError
        if (failure.status === 409) {
          reload(t('licenseSelection.message_the_latest_choices_have_been_loaded', { message: failure.message }))
          return
        }
        const id = (failure.detail as { resource_id?: number } | undefined)?.resource_id
        const row = removed.find(p => p.id === id && !confirmed.includes(p.id))
        if (failure.status === 422 && failure.code === 'license_print_confirmation_required' && row) {
          if (confirmRemoval(row, t)) {
            confirmedRemovals.current.add(row.id)
            continue
          }
        } else {
          setError(failure.message)
        }
        setSaving(false)
        return
      }
    }
  }
  const count = limit('printers')
  return (
    <Card padding="lg">
      <h3 className="font-semibold" id="license-choices">{t('licenseSelection.active_printers_and_users')}</h3>
      <p className="my-2 text-sm">{count < roster.printers.length
        ? count === 0 ? t('licenseSelection.the_license_does_not_cover_any_printers') : t('licenseSelection.choose_the_count_printer_that_stays_active', { count })
        : t('licenseSelection.all_active_printers_are_covered')}</p>
      <p className="mb-4 text-sm">{t('licenseSelection.to_change_a_choice_clear_it_first')}</p>
      <fieldset disabled={saving} aria-labelledby="license-choices" className="min-w-0 space-y-4">
        {(['printers', 'users'] as const).map(kind => (
          <Choices key={kind} title={kind === 'printers' ? t('nav.printers') : t('permissions.users')} rows={roster[kind]}
            selected={draft[kind]} limit={limit(kind)}
            change={(ids, confirmedId) => {
              if (kind === 'printers') {
                ids.forEach(id => confirmedRemovals.current.delete(id))
                if (confirmedId !== undefined) confirmedRemovals.current.add(confirmedId)
              }
              setError('')
              setDraft({ ...draft, [kind]: ids })
            }} />
        ))}
        {!complete && <p role="status">{t('licenseSelection.fill_all_available_places_before_saving')}</p>}
        {error && <p role="alert">{error}</p>}
        <Button type="button" className="min-h-11" disabled={!complete || saving} onClick={save}>{t('licenseSelection.save_choices')}</Button>
      </fieldset>
    </Card>
  )
}

export default function LicenseSelection({ audience }: { audience: string }) {
  const { t } = useTranslation()
  const [message, setMessage] = useState('')
  const { data, error, isFetching, refetch } = useQuery({
    queryKey: ['license-selection', audience], queryFn: loadChoices,
    retry: false, gcTime: 0, refetchOnMount: 'always', refetchOnWindowFocus: false, refetchOnReconnect: false,
  })
  if (isFetching) return <p role="status">{t('licenseSelection.loading_choices')}</p>
  if (error) {
    if ((error as ApiError).status === 403) return null
    return <p role="alert">{error.message} <Button className="min-h-11" onClick={() => refetch()}>{t('common.try_again')}</Button></p>
  }
  if (!data) return null
  return <>
    {message && <p role="status">{message}</p>}
    <SelectionForm key={data.policy.revision} roster={data} reload={text => { setMessage(text); void refetch() }} />
  </>
}
