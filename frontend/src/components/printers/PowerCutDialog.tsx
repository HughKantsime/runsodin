import { Button, Modal } from '../ui'

export interface BusyPlug {
  busy_printers: string[]
  hidden_count: number
}

export default function PowerCutDialog({ busy, cancel, confirm }: { busy: BusyPlug; cancel: () => void; confirm: () => void }) {
  const names = [...busy.busy_printers]
  const count = names.length + busy.hidden_count
  if (busy.hidden_count) names.push(`${busy.hidden_count} other printer${busy.hidden_count === 1 ? '' : 's'}`)
  const subject = names.length > 1 ? `${names.slice(0, -1).join(', ')} and ${names[names.length - 1]}` : names[0]
  return (
    <Modal isOpen alert title="Turn off this plug?" size="sm" mobileSheet={false} onClose={cancel}>
      <p className="text-sm [overflow-wrap:anywhere]">
        {subject} {count === 1 ? 'is' : 'are'} printing on this plug. Turning it off will cut {count === 1 ? 'its power and fail that print.' : 'their power and fail those prints.'}
      </p>
      <div className="mt-5 flex flex-wrap justify-end gap-3">
        <Button className="min-h-11" variant="secondary" onClick={cancel}>Cancel</Button>
        <Button className="min-h-11" variant="danger" onClick={confirm}>Turn off anyway</Button>
      </div>
    </Modal>
  )
}
