import {useEffect, useRef, useState} from 'react'
import {productionHistory, type Inspection, type RecoveryCheck, type ReviewAnswer} from '../../api/production'
import {square, type SquareStatus} from '../../api/square'
import {useTranslation} from '../../contexts/I18nContext'
import {formatDate} from '../../utils/shared'
import Modal from '../ui/Modal'
import {outputLabel} from './orderValues'

type Outputs = Inspection['outputs']

export function OutputSummary({outputs}: {outputs: Outputs}) {
  const {t} = useTranslation()
  return <>{outputs.map(o => <p key={`${o.product_id}-${o.kind}`}>{t('addition.accepted_rejected', {
    product_name:o.product_name, kind:outputLabel(o.kind,t), accepted:o.accepted, rejected:o.rejected,
    last:o.disposition==='in_baseline' ? t('addition.counted_in_baseline')
      : o.send_quantity!==undefined ? t('addition.to_send', {send_quantity:o.send_quantity}) : '',
  })}</p>)}</>
}

interface Props {
  id: string
  outputs: Outputs
  close: () => void
  saved: (result: RecoveryCheck) => void
}

function startingCount(status: SquareStatus, product: number) {
  return status.mappings.find(m => m.product_id === product)?.stock_baseline
}

export default function ReviewStockAddition({id, outputs, close, saved}: Props) {
  const {t, formatLocale} = useTranslation()
  const [status, setStatus] = useState<SquareStatus>()
  const [answer, setAnswer] = useState<ReviewAnswer>()
  const [error, setError] = useState('')
  const [busy, setBusy] = useState(false)
  const saving = useRef(false)
  const posted = outputs.filter(o => (o.send_quantity ?? o.accepted) > 0)
  const products = [...new Set(posted.map(o => o.product_id))]
  const button = 'rounded-md border border-[var(--brand-card-border)] px-3 py-2 disabled:opacity-50'

  useEffect(() => {
    let active = true
    square.status().then(value => { if (active) setStatus(value) })
      .catch(e => { if (active) setError(e instanceof Error && e.message ? e.message : t('request.failed')) })
    return () => { active = false }
  }, [])

  async function submit() {
    if (!answer || !status || saving.current) return
    saving.current = true
    setBusy(true)
    setError('')
    try {
      const latest = await square.status()
      if (!latest.revision) throw new Error(t('square.not_connected'))
      // A fresh revision must not bind the answer to a count the administrator never saw.
      if (products.some(pid => startingCount(status, pid)?.version !== startingCount(latest, pid)?.version)) {
        setStatus(latest)
        setAnswer(undefined)
        setError(t('addition.count_changed'))
        return
      }
      saved(await productionHistory.review(id, latest.revision, answer))
    } catch (e) {
      setError(e instanceof Error ? e.message : t('request.failed'))
    } finally {
      saving.current = false
      setBusy(false)
    }
  }

  return <Modal isOpen onClose={close} closeDisabled={busy} title={t('addition.review_question')}>
    <form className="space-y-4 break-words" onSubmit={e=>{e.preventDefault();void submit()}}>
      {!status && !error && <p role="status">{t('common.loading')}</p>}
      {status && products.map(pid => {
        const count = startingCount(status, pid)
        return <div key={pid} className="[overflow-wrap:anywhere]">
          <OutputSummary outputs={posted.filter(o => o.product_id === pid)}/>
          <p>{count ? t('square.starting_count', {quantity:count.quantity, date:formatDate(count.at, formatLocale)}) : t('square.no_starting_count')}</p>
        </div>
      })}
      <fieldset className="min-w-0 space-y-3" disabled={busy || !status?.revision}>
        <legend className="sr-only">{t('addition.review_question')}</legend>
        <label className="block"><input type="radio" required name="answer" checked={answer==='not_counted'} onChange={()=>setAnswer('not_counted')}/> {t('addition.not_counted')}</label>
        <label className="block"><input type="radio" required name="answer" checked={answer==='counted'} onChange={()=>setAnswer('counted')}/> {t('addition.already_counted')}</label>
      </fieldset>
      {(error || (status && !status.revision)) && <p role="alert" className="text-red-400">{error || t('square.not_connected')}</p>}
      <div className="flex flex-wrap gap-2">
        <button className={button} disabled={busy} type="button" onClick={close}>{t('common.cancel')}</button>
        <button className={button} disabled={busy || !answer} type="submit">{answer==='counted' ? t('addition.withdraw') : t('addition.keep_to_send')}</button>
      </div>
    </form>
  </Modal>
}
