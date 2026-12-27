import { useEffect, useState } from 'react'
import { useQuery } from '@tanstack/react-query'
import { archives, spools } from '../../api'
import { Button, Input, Modal } from '../../components/ui'
import { useTranslation } from '../../contexts/I18nContext'
import { reasonText } from '../../i18n/accountingCause'
import type { Spool } from '../../types'
import { type ShortfallProps, useShortfallAction } from './FilamentShortfall'

const field = 'block min-h-11 w-full min-w-0 max-w-full rounded-md border border-[var(--brand-card-border)] bg-[var(--brand-input-bg)] p-2'

function rollLabel(spool: Spool) {
  return [`#${spool.id}`, spool.filament_brand, spool.filament_name, spool.color_name].filter(Boolean).join(' ')
}

export default function MoveFilamentShortfall(props: ShortfallProps) {
  const { t } = useTranslation()
  const { archive } = props
  const { note, setNote, busy, error, reload, alert, grams, close, submit } = useShortfallAction(props)
  const [source, setSource] = useState<number>()
  const [target, setTarget] = useState('')
  const options = useQuery({
    queryKey: ['filament-shortfall-options', archive.id], queryFn: () => archives.filamentShortfallOptions(archive.id),
    retry: false, gcTime: 0, refetchOnWindowFocus: false,
  })
  const rolls = useQuery({ queryKey: ['settlement-spools'], queryFn: () => spools.list(), retry: false })
  const entries = options.data?.entries ?? []
  const from = entries.find(item => item.spool_id === source) ?? entries[0]
  const refused = options.isSuccess && (!options.data.movable || !from)
  useEffect(() => { if (refused) alert.current?.focus() }, [refused, alert])
  const amount = from ? grams.format(from.shortfall_g) : ''
  const used = new Set(archive.consumption?.map(item => item.spool_id))
  const available = (rolls.data ?? []).filter(roll => roll.id !== from?.spool_id && !used.has(roll.id)
    && roll.status !== 'archived' && roll.spoolman_spool_id == null)
  const suggested = (options.data?.suggested ?? []).flatMap(item => {
    const roll = available.find(row => row.id === item.spool_id)
    return roll ? [{ roll, fell: grams.format(item.fell_g) }] : []
  })
  const others = available.filter(row => !suggested.some(({ roll }) => roll.id === row.id))
  const locked = busy || reload
  const ready = !locked && available.some(roll => String(roll.id) === target)
  const save = () => {
    if (!ready || !from || !options.data?.movable) return
    return submit(() => archives.moveFilamentShortfall(archive.id, {
      from_spool_id: from.spool_id, to_spool_id: Number(target), note: note.trim(),
    }))
  }
  const onClose = () => {
    if (refused) props.onClose(true)
    else close()
  }

  return <Modal isOpen onClose={onClose} closeDisabled={busy} title={t('archive.another_roll_took_over')}>
    <div className="min-w-0 space-y-3 text-sm [overflow-wrap:anywhere]">
      {refused ? <p ref={alert} tabIndex={-1} role="alert">
        {reasonText(t, options.data) || t('archive.reload_this_print_before_trying_again')}
      </p> : options.isError || rolls.isError ? <div role="alert">
        {t(options.isError ? 'archive.could_not_load_filament_details' : 'archive.could_not_load_spools')}
        <Button variant="secondary" className="min-h-11" onClick={() => {
          if (options.isError) void options.refetch()
          if (rolls.isError) void rolls.refetch()
        }}>{t('common.retry')}</Button>
      </div> : options.isPending || rolls.isPending ? <p role="status">{t('archive.loading_filament_details')}</p>
        : <>
          {entries.map(item => <p key={item.spool_id}>{t('archive.shortfall_line', {
            spool_id: item.spool_id, grams: grams.format(item.grams_used), shortfall: grams.format(item.shortfall_g),
          })}</p>)}
          {entries.length > 1 && <label className="block">{t('archive.roll_that_ran_out')}
            <select className={field} disabled={locked} value={from.spool_id}
              onChange={event => { setSource(Number(event.target.value)); setTarget('') }}>
              {entries.map(item => <option key={item.spool_id} value={item.spool_id}>{t('archive.spool_number', { number: item.spool_id })}</option>)}
            </select>
          </label>}
          <label className="block">{t('archive.roll_that_took_over')}
            <select className={field} disabled={locked} value={target} onChange={event => setTarget(event.target.value)}>
              <option value="">{t('spoolTag.choose')}</option>
              {suggested.length > 0 && <optgroup label={t('archive.suggested_rolls')}>
                {suggested.map(({ roll, fell }) => <option key={roll.id} value={roll.id}>
                  {rollLabel(roll)} · {t('archive.ams_reading_fell', { grams: fell })}
                </option>)}
              </optgroup>}
              {others.map(roll => <option key={roll.id} value={roll.id}>{rollLabel(roll)}</option>)}
            </select>
          </label>
          <p>{t('archive.move_shortfall_explanation', { grams: amount, from: from.spool_id })}</p>
          <Input label={t('failure.note')} className="min-h-11 min-w-0 max-w-full" maxLength={200} disabled={locked}
            value={note} onChange={event => setNote(event.target.value)} />
        </>}
      {error && <p ref={alert} tabIndex={-1} role="alert">{error}</p>}
      <div className="flex flex-wrap gap-2">
        <Button variant="secondary" className="min-h-11" disabled={busy} onClick={onClose}>{t('common.cancel')}</Button>
        {from && options.data?.movable && <Button className="min-h-11 max-w-full whitespace-normal break-words"
          disabled={!ready || options.isError || rolls.isError} onClick={save}>{t('archive.move_grams', { grams: amount })}</Button>}
      </div>
    </div>
  </Modal>
}
