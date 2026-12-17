import { useTranslation } from '../../contexts/I18nContext'
import {useState} from 'react'
import type {SettlementItem, SettlementOutcome, SettlementStatement} from '../../api/production'
import Modal from '../ui/Modal'

interface Props {
  items: SettlementItem[]
  close: () => void
  submit: (statement: SettlementStatement) => void
}

export default function SettleStockAddition({items, close, submit}: Props) {
  const { t } = useTranslation()
  const [outcome, setOutcome] = useState<SettlementOutcome>()
  const [note, setNote] = useState('')
  const [attested, setAttested] = useState(false)
  const button = 'rounded-md border border-[var(--brand-card-border)] px-3 py-2 disabled:opacity-50'

  return <Modal isOpen onClose={close} title={t('addition.settle_square_stock_addition')}>
    <form className="space-y-4 break-words" onSubmit={e=>{
      e.preventDefault()
      if (outcome && attested && note.trim()) submit({outcome, note:note.trim(), attested:true})
    }}>
      <ul>{items.map((item,i)=><li key={i}>{t('addition.at', { quantity: item.quantity, product: item.product, location: item.location, location_id: item.location_id })}</li>)}</ul>
      <fieldset className="space-y-2">
        <legend>{t('addition.what_does_square_show')}</legend>
        <label className="block"><input type="radio" name="outcome" required checked={outcome==='applied'} onChange={()=>setOutcome('applied')}/> {t('addition.square_has_it')}</label>
        <label className="block"><input type="radio" name="outcome" required checked={outcome==='not_applied'} onChange={()=>setOutcome('not_applied')}/> {t('addition.square_does_not_have_it')}</label>
      </fieldset>
      {outcome==='not_applied'&&<div><p>{t('addition.odin_will_not_send_this')}</p>
        {items.map((item,i)=><p key={i}>{t('addition.add_at_in_square_yourself', { quantity: item.quantity, product: item.product, location: item.location })}</p>)}
        <p>{t('addition.until_you_add_those_units')}</p>
      </div>}
      <label className="block">{t('planner.note')}<textarea required maxLength={500} value={note} onChange={e=>setNote(e.target.value)}
        className="block w-full rounded-md border border-[var(--brand-card-border)] bg-[var(--brand-content-bg)] p-2"/></label>
      <label className="block"><input type="checkbox" required checked={attested} onChange={e=>setAttested(e.target.checked)}/> {t('addition.i_looked_at_this_item')}</label>
      <p>{t('addition.your_statement_is_a_record')}</p>
      <div className="flex flex-wrap gap-2"><button className={button} type="button" onClick={close}>{t('common.cancel')}</button>
        <button className={button} disabled={!outcome||!attested||!note.trim()} type="submit">{t('addition.record_statement')}</button></div>
    </form>
  </Modal>
}
