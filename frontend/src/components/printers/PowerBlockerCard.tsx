import { useEffect, useRef, useState, type Ref } from 'react'
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { printers } from '../../api'
import type { ApiError } from '../../api/client'
import type { PowerBlocker } from '../../api/printers'
import { useMediaQuery } from '../../hooks/useMediaQuery'
import { Button, Card, Modal } from '../ui'
import DispatchRecoveryPanel from './DispatchRecoveryPanel'

type VisibleBlock = Extract<PowerBlocker, { redacted: false }>
const readings = {
  on: 'The plug reports ON',
  off: 'The plug reports OFF',
  unreadable: 'ODIN could not read the plug.',
  settings_changed: 'The plug settings changed after this command. ODIN is not reading the new plug.',
  not_readable_mqtt: 'ODIN cannot read MQTT plugs.',
}
const localTime = (stamp: string) => new Date(stamp).toLocaleString()

type Selection = { printerId: number; operation: string; revision: number }
type Submission = { selection: Selection; phrase: string }

function Reading({ printerId, operation }: Pick<Selection, 'printerId' | 'operation'>) {
  const state = useQuery({
    queryKey: ['blocked-plug', printerId, operation],
    queryFn: () => printers.blockedPlugState(printerId, operation),
    retry: false, gcTime: 0, refetchOnWindowFocus: false, refetchOnMount: 'always',
  })
  const value = state.isError ? 'unreadable' : state.data?.state ?? 'unreadable'
  const readAt = new Date(state.dataUpdatedAt).toLocaleTimeString([], { hour: '2-digit', minute: '2-digit', hour12: false })
  return <div className="flex flex-wrap items-center gap-2">
    <p role="status">{state.isFetching ? 'Reading the plug…' : value === 'on' || value === 'off'
      ? `${readings[value]} (read at ${readAt}).` : readings[value]}</p>
    <Button variant="ghost" disabled={state.isFetching} onClick={() => void state.refetch()}>Read again</Button>
  </div>
}

function Block({ printerId, item, clear, waitRef }: {
  waitRef?: Ref<HTMLParagraphElement>
  printerId: number; item: VisibleBlock; clear: (item: VisibleBlock) => void
}) {
  const phone = useMediaQuery('(max-width: 639px)')
  const seconds = item.seconds_remaining
  const origin = item.automatic ? (item.command === 'OFF' ? 'automatic, after a print' : 'automatic') : 'manual'
  return <Card className="mb-4 min-w-0 space-y-2 break-words text-sm">
    <h2 className="font-medium">ODIN MAY have sent Power {item.command} to the plug at {localTime(item.command_started_at)} ({origin}).</h2>
    <p>ODIN does not know whether the plug switched, or whether a copy of that command is still on its way.</p>
    <p>{item.blocks_dispatch ? 'Print starts and plug control are paused for this printer.' : 'Manual control of this plug is paused.'}</p>
    {item.can_attest && <Reading printerId={printerId} operation={item.operation} />}
    {seconds === null ? <p ref={waitRef} tabIndex={-1}>{item.wait_message}</p>
      : seconds > 0 && <p ref={waitRef} tabIndex={-1}>Wait {Math.floor(seconds / 60)} min {seconds % 60} s. {item.wait_message}</p>}
    {!item.can_attest ? <p>Ask an administrator.</p> : phone ? <p>Clear this from ODIN on a computer.</p>
      : <Button disabled={seconds !== 0} onClick={() => clear(item)}>Clear this block</Button>}
  </Card>
}

export default function PowerBlockerCard({ printerId }: { printerId: number }) {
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
        ? `${result.attested_by_name} already cleared this block at ${localTime(result.attested_at)}.`
        : result.status === 'finished_by_odin' ? 'ODIN already finished this command.' : 'Block cleared. ODIN recorded your name.' })
    },
    onError: (error: ApiError, { selection }) => {
      const detail = error.detail as { code?: string; seconds_remaining?: number; message?: string } | undefined
      const seconds = detail?.seconds_remaining
      const wait = detail?.code === 'clock_unavailable'
        ? { seconds_remaining: null, wait_message: detail.message || error.message }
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
      setNotice({ printerId: selection.printerId, message: error.message || 'ODIN could not confirm the change. Check the block again.' })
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
    {query.isError && <p role="alert" className="mb-4 text-sm">ODIN could not check for smart plug blocks.</p>}
    {items.map((item, index) => item.redacted === true
      ? <Card key={index} className="mb-4 text-sm">{item.reason === 'deleted_printer'
        ? 'This plug is blocked by a command from a printer that no longer exists. Ask the platform administrator.'
        : 'This plug is blocked by a command from another organisation. Ask the platform administrator.'}</Card>
      : <Block key={item.operation} printerId={printerId} item={item}
        waitRef={notice?.printerId === printerId && 'operation' in notice && notice.operation === item.operation
          && notice.revision === item.revision ? resultRef : undefined}
        clear={block => {
          setNotice(null); setPhrase(''); setSelected({ printerId, operation: block.operation, revision: block.revision })
        }} />)}
    <Modal isOpen={!!active} onClose={close} title="Clear this block">
      {active && <div className="space-y-4 text-sm">
        <Reading printerId={printerId} operation={active.operation} />
        <p>A delayed copy of this command could still reach the plug and switch it, even after you clear this. To rule that out, restart ODIN first (restart the container or service), then check the plug.</p>
        <p>By clearing this block, you confirm that you checked the plug and agree to the following statement.</p>
        <p>I restarted every ODIN server after {localTime(active.command_started_at)}, or I accept that the plug may still switch once.</p>
        <p>ODIN relies on your word and records your name. Once all blocks are cleared, ODIN can start prints and switch the plug again.</p>
        <label className="block">Type CHECKED
          <input className="mt-1 block w-full rounded border border-[var(--brand-card-border)] bg-[var(--brand-input-bg)] p-2"
            autoComplete="off" disabled={pendingHere} value={phrase} onChange={event => setPhrase(event.target.value)} />
        </label>
        <div className="flex flex-wrap justify-end gap-2">
          <Button variant="ghost" disabled={pendingHere} onClick={close}>Cancel</Button>
          <Button disabled={phrase !== 'CHECKED' || decision.isPending} onClick={confirm}>Confirm and clear</Button>
        </div>
      </div>}
    </Modal>
    <DispatchRecoveryPanel printerId={printerId} suppressQuiet={items.length > 0 || query.isPending || query.isError} />
  </>
}
