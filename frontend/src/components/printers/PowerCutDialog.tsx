/// <reference lib="es2021.intl" />
import { english } from '../../i18n/translate'
import { Button, Modal } from '../ui'

export interface BusyPlug {
  busy_printers: string[]
  hidden_count: number
}

export default function PowerCutDialog({ busy, cancel, confirm, t = english }: { t?: typeof english; busy: BusyPlug; cancel: () => void; confirm: () => void }) {
  const names = [...busy.busy_printers]
  const count = names.length + busy.hidden_count
  if (busy.hidden_count) names.push(t('power.other', { count: busy.hidden_count }))
  const subject = t.locale !== 'en'
    ? new Intl.ListFormat(t.locale).format(names)
    : names.length > 1
      ? t('power.list', { first: names.slice(0, -1).join(', '), last: names[names.length - 1] })
      : names[0]
  return (
    <Modal closeLabel={t('common.close')} isOpen alert title={t('power.title')} size="sm" mobileSheet={false} onClose={cancel}>
      <p className="text-sm [overflow-wrap:anywhere]">
        {t('power.warning', { count, printers: subject })}
      </p>
      <div className="mt-5 flex flex-wrap justify-end gap-3">
        <Button className="min-h-11" variant="secondary" onClick={cancel}>{t('common.cancel')}</Button>
        <Button className="min-h-11" variant="danger" onClick={confirm}>{t('power.confirm')}</Button>
      </div>
    </Modal>
  )
}
