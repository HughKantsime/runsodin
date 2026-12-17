import { requestMessage } from '../../i18n/requestError'
import { useTranslation } from '../../contexts/I18nContext'
import { useEffect, useRef, useState, type Ref } from 'react'
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { printers } from '../../api'
import type { ApiError } from '../../api/client'
import type { PowerBlocker } from '../../api/printers'
import { useMediaQuery } from '../../hooks/useMediaQuery'
import { Button, Card, Modal } from '../ui'
import DispatchRecoveryPanel from './DispatchRecoveryPanel'

type VisibleBlock = Extract<PowerBlocker, { redacted: false }>

type Selection = { printerId: number; operation: string; revision: number }
type Submission = { selection: Selection; phrase: string }

function Reading({ printerId, operation }: Pick<Selection, 'printerId' | 'operation'>) {
  const { t, formatLocale } = useTranslation()
  const state = useQuery({
    queryKey: ['blocked-plug', printerId, operation],
    queryFn: () => printers.blockedPlugState(printerId, operation),
    retry: false, gcTime: 0, refetchOnWindowFocus: false, refetchOnMount: 'always',
  })
  const value = state.isError ? 'unreadable' : state.data?.state ?? 'unreadable'
  const readAt = new Date(state.dataUpdatedAt).toLocaleTimeString(formatLocale ?? [], { hour: '2-digit', minute: '2-digit', hour12: false })
  const readings = {
    on: t('plug.on', { time: readAt }),
    off: t('plug.off', { time: readAt }),
    unreadable: t('plug.unreadable'),
    settings_changed: t('plug.changed'),
    not_readable_mqtt: t('plug.mqtt'),
  }
  return <div className="flex flex-wrap items-center gap-2">
    <p role="status">{state.isFetching ? t('plug.reading') : Object.prototype.hasOwnProperty.call(readings, value) ? readings[value] : value}</p>
    <Button variant="ghost" disabled={state.isFetching} onClick={() => void state.refetch()}>{t('plug.again')}</Button>
  </div>
}

function Block({ printerId, item, clear, waitRef }: {
  waitRef?: Ref<HTMLParagraphElement>
  printerId: number; item: VisibleBlock; clear: (item: VisibleBlock) => void
}) {
  const { t, formatLocale } = useTranslation()
  const phone = useMediaQuery('(max-width: 639px)')
  const seconds = item.seconds_remaining
  const command = item.command === 'ON' ? t('setupPrinter.plug_on') : item.command === 'OFF' ? t('setupPrinter.plug_off')
    : item.command === 'TOGGLE' ? t('setupPrinter.plug_toggle') : item.command
  const origin = item.automatic ? (item.command === 'OFF' ? t('plug.after') : t('plug.auto')) : t('plug.manual')
  return <Card className="mb-4 min-w-0 space-y-2 break-words text-sm">
    <h2 className="font-medium">{t('plug.possible', { command, time: new Date(item.command_started_at).toLocaleString(formatLocale), origin })}</h2>
    <p>{t('plug.uncertain')}</p>
    <p>{item.blocks_dispatch ? t('plug.paused') : t('plug.control')}</p>
    {item.can_attest && <Reading printerId={printerId} operation={item.operation} />}
    {seconds === null ? <p ref={waitRef} tabIndex={-1}>{item.wait_message}</p>
      : seconds > 0 && <p ref={waitRef} tabIndex={-1}>{t('plug.wait', { minutes: Math.floor(seconds / 60), seconds: seconds % 60 })} {item.wait_message}</p>}
    {!item.can_attest ? <p>{t('plug.ask')}</p> : phone ? <p>{t('plug.computer')}</p>
      : <Button disabled={seconds !== 0} onClick={() => clear(item)}>{t('plug.clear')}</Button>}
  </Card>
}

export default function PowerBlockerCard({ printerId }: { printerId: number }) {
  const { t, formatLocale } = useTranslation()
  const client = useQueryClient()
  const phone = useMediaQuery('(max-width: 639px)')
  const [selected, setSelected] = useState<Selection | null>(null)
  const [phrase, setPhrase] = useState('')
  const [notice, setNotice] = useState<{ printerId: number; message: string } | Selection | null>(null)
  const resultRef = useRef<HTMLParagraphElement>(null)
  const submitting = useRef<Selection | null>(null)
  const query = useQuery({
    queryKey: ['power-blockers', printerId], queryFn: () => printers.powerBlockers(printerId),
    enabled: Number.isInteger(printerId) && printerId > 0, retry: false, gcTime: 0,
    refetchInterval: q => q.state.data?.some(item => item.redacted === false && item.seconds_remaining !== 0) ? 5000 : 30000,
  })
  const items = query.data ?? []
  const active = !phone && selected?.printerId === printerId && items.find((item): item is VisibleBlock =>
    item.redacted === false && item.operation === selected.operation && item.revision === selected.revision
    && item.can_attest && item.seconds_remaining === 0)
  useEffect(() => {
    if (!active) { setSelected(null); setPhrase('') }
  }, [active])
  useEffect(() => {
    if (notice && !active) resultRef.current?.focus()
  }, [notice, active])
  function close() {
    if (submitting.current !== selected) setSelected(null)
  }
  const decision = useMutation({
    mutationFn: ({ selection, phrase }: Submission) =>
      printers.attestPower(selection.printerId, selection.operation, selection.revision, phrase),
    retry: false,
    onSuccess: (result, { selection }) => {
      setNotice({ printerId: selection.printerId, message: result.status === 'already_cleared'
        ? t('plug.already', { name: result.attested_by_name, time: new Date(result.attested_at).toLocaleString(formatLocale) })
        : result.status === 'finished_by_odin' ? t('plug.finished') : result.status === 'cleared' ? t('plug.cleared') : result.status })
    },
    onError: (error: ApiError, { selection }) => {
      const detail = error.detail as { code?: string; seconds_remaining?: number; message?: string } | undefined
      const seconds = detail?.seconds_remaining
      const wait = detail?.code === 'clock_unavailable'
        ? { seconds_remaining: null, wait_message: detail.message || requestMessage(error, t) || '' }
        : detail?.code === 'too_young' && typeof seconds === 'number'
          ? { seconds_remaining: seconds, wait_message: detail.message } : null
      if (error.status === 409 && wait) {
        // Keep one server response, replaced by the next listing.
        client.setQueryData<PowerBlocker[]>(['power-blockers', selection.printerId], rows => rows?.map(row =>
          row.redacted === false && row.operation === selection.operation && row.revision === selection.revision
            ? { ...row, ...wait } : row))
        setNotice(selection)
        return
      }
      setNotice({ printerId: selection.printerId, message: requestMessage(error, t) || t('plug.failed') })
    },
    onSettled: async (_, __, { selection }) => {
      setSelected(current => current === selection ? null : current)
      const id = selection.printerId
      await Promise.all([['power-blockers', id], ['dispatch-recovery', id], ['jobs'], ['printer', id]]
        .map(queryKey => client.invalidateQueries({ queryKey })))
      submitting.current = null
    },
  })
  const pendingHere = decision.isPending && decision.variables?.selection === selected
  function confirm() {
    if (!active || !selected || phrase !== 'CHECKED' || submitting.current) return
    submitting.current = selected
    decision.mutate({ selection: selected, phrase })
  }
  return <>
    {notice?.printerId === printerId && 'message' in notice && <p role="status" ref={resultRef} tabIndex={-1} className="mb-4 text-sm">{notice.message}</p>}
    {query.isError && <p role="alert" className="mb-4 text-sm">{t('plug.check')}</p>}
    {items.map((item, index) => item.redacted === true
      ? <Card key={index} className="mb-4 text-sm">{item.reason === 'deleted_printer'
        ? t('plug.deleted')
        : t('plug.org')}</Card>
      : <Block key={item.operation} printerId={printerId} item={item}
        waitRef={notice?.printerId === printerId && 'operation' in notice && notice.operation === item.operation
          && notice.revision === item.revision ? resultRef : undefined}
        clear={block => {
          setNotice(null); setPhrase(''); setSelected({ printerId, operation: block.operation, revision: block.revision })
        }} />)}
    <Modal closeLabel={t('common.close')} isOpen={!!active} onClose={close} title={t('plug.clear')}>
      {active && <div className="space-y-4 text-sm">
        <Reading printerId={printerId} operation={active.operation} />
        <p>{t('plug.delayed')}</p>
        <p>{t('plug.agree')}</p>
        <p>{t('plug.restart', { time: new Date(active.command_started_at).toLocaleString(formatLocale) })}</p>
        <p>{t('plug.record')}</p>
        <label className="block">{t('plug.type')}
          <input className="mt-1 block w-full rounded border border-[var(--brand-card-border)] bg-[var(--brand-input-bg)] p-2"
            autoComplete="off" disabled={pendingHere} value={phrase} onChange={event => setPhrase(event.target.value)} />
        </label>
        <div className="flex flex-wrap justify-end gap-2">
          <Button variant="ghost" disabled={pendingHere} onClick={close}>{t('common.cancel')}</Button>
          <Button disabled={phrase !== 'CHECKED' || decision.isPending} onClick={confirm}>{t('plug.confirm')}</Button>
        </div>
      </div>}
    </Modal>
    <DispatchRecoveryPanel printerId={printerId} suppressQuiet={items.length > 0 || query.isPending || query.isError} />
  </>
}
