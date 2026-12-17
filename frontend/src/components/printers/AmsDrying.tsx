import { english } from '../../i18n/translate'
import type { Printer } from '../../types/printer'
import { durationLabel, materialLabel } from '../../utils/shared'

function timeLeft(minutes: number) {
  const hours = Math.floor(minutes / 60)
  const rest = minutes % 60
  return [hours && `${hours} h`, rest && `${rest} min`].filter(Boolean).join(' ')
}

export default function AmsDrying({ units, t = english }: { units?: Printer['ams_drying']; t?: typeof english }) {
  const messages = {
    checking: t('drying.preparing'), drying: t('drying.active'), cooling: t('drying.cooling'),
    stopping: t('drying.stopping'), error: t('drying.error'), heat_out_of_control: t('drying.heat'),
  }
  return <>{units?.map(({ unit, label, status, minutes_left, target_temp_c, filament }) => {
    if (!status || status === 'off') return null
    const warning = status === 'error' || status === 'heat_out_of_control'
    const message = status === 'drying' && minutes_left > 0
      ? t('drying.remaining', { time: t.locale === 'en' ? timeLeft(minutes_left) : durationLabel(minutes_left, t) }) : Object.prototype.hasOwnProperty.call(messages, status) ? messages[status] : status
    return <p key={unit} role={warning ? 'alert' : 'status'}
      className={`my-2 min-w-0 text-sm [overflow-wrap:anywhere] ${warning ? 'rounded border border-amber-500 p-2 font-semibold' : ''}`}>
      {label || `AMS ${unit + 1}`} · {message}
      {status === 'drying' && target_temp_c != null && <> · <span className="sr-only">{t('drying.target')} </span>{target_temp_c} °C</>}
      {status === 'drying' && filament && <> · {materialLabel(filament)}</>}
    </p>
  })}</>
}
