import type { Printer } from '../../types/printer'
import { materialLabel } from '../../utils/shared'

const messages = {
  checking: 'Getting ready to dry',
  drying: 'Drying',
  cooling: 'Cooling after drying',
  stopping: 'Stopping drying',
  error: 'Drying fault. Check the AMS.',
  heat_out_of_control: 'The AMS cannot stop heating. Go to the printer now.',
}

function timeLeft(minutes: number) {
  const hours = Math.floor(minutes / 60)
  const rest = minutes % 60
  return [hours && `${hours} h`, rest && `${rest} min`].filter(Boolean).join(' ')
}

export default function AmsDrying({ units }: { units?: Printer['ams_drying'] }) {
  return <>{units?.map(({ unit, label, status, minutes_left, target_temp_c, filament }) => {
    if (!status || status === 'off' || !messages[status]) return null
    const warning = status === 'error' || status === 'heat_out_of_control'
    const left = status === 'drying' && minutes_left > 0 ? `, ${timeLeft(minutes_left)} left` : ''
    return <p key={unit} role={warning ? 'alert' : 'status'}
      className={`my-2 min-w-0 text-sm [overflow-wrap:anywhere] ${warning ? 'rounded border border-amber-500 p-2 font-semibold' : ''}`}>
      {label || `AMS ${unit + 1}`} · {messages[status]}{left}
      {status === 'drying' && target_temp_c != null && <> · <span className="sr-only">Target temperature </span>{target_temp_c} °C</>}
      {status === 'drying' && filament && <> · {materialLabel(filament)}</>}
    </p>
  })}</>
}
