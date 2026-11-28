import {useState} from 'react'
import type {SettlementItem, SettlementOutcome, SettlementStatement} from '../../api/production'
import Modal from '../ui/Modal'

interface Props {
  items: SettlementItem[]
  close: () => void
  submit: (statement: SettlementStatement) => void
}

export default function SettleStockAddition({items, close, submit}: Props) {
  const [outcome, setOutcome] = useState<SettlementOutcome>()
  const [note, setNote] = useState('')
  const [attested, setAttested] = useState(false)
  const button = 'rounded-md border border-[var(--brand-card-border)] px-3 py-2 disabled:opacity-50'

  return <Modal isOpen onClose={close} title="Settle Square stock addition">
    <form className="space-y-4 break-words" onSubmit={e=>{
      e.preventDefault()
      if (outcome && attested && note.trim()) submit({outcome, note:note.trim(), attested:true})
    }}>
      <ul>{items.map((item,i)=><li key={i}>{item.quantity} × {item.product} at {item.location} ({item.location_id})</li>)}</ul>
      <fieldset className="space-y-2">
        <legend>What does Square show?</legend>
        <label className="block"><input type="radio" name="outcome" required checked={outcome==='applied'} onChange={()=>setOutcome('applied')}/> Square has it</label>
        <label className="block"><input type="radio" name="outcome" required checked={outcome==='not_applied'} onChange={()=>setOutcome('not_applied')}/> Square does not have it</label>
      </fieldset>
      {outcome==='not_applied'&&<div><p>ODIN will not send this again.</p>
        {items.map((item,i)=><p key={i}>Add {item.quantity} × {item.product} at {item.location} in Square yourself.</p>)}
        <p>Until you add those units in Square, print-next no longer counts them as pending and may suggest printing too many.</p>
      </div>}
      <label className="block">Note<textarea required maxLength={500} value={note} onChange={e=>setNote(e.target.value)}
        className="block w-full rounded-md border border-[var(--brand-card-border)] bg-[var(--brand-content-bg)] p-2"/></label>
      <label className="block"><input type="checkbox" required checked={attested} onChange={e=>setAttested(e.target.checked)}/> I looked at this item's history in Square</label>
      <p>Your statement is a record, not a verification. ODIN checks Square history again before saving.</p>
      <div className="flex flex-wrap gap-2"><button className={button} type="button" onClick={close}>Cancel</button>
        <button className={button} disabled={!outcome||!attested||!note.trim()} type="submit">Record statement</button></div>
    </form>
  </Modal>
}
