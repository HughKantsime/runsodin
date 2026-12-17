import type { Printer } from '../../types/printer'

export default function PrintTimeComparison({ factor, samples, used_for_planning }: NonNullable<Printer['real_print_times']>) {
  const difference = Math.abs(Math.round(factor * 1000) - 1000)
  const comparison = difference <= 20
    ? 'about as long as'
    : `${factor >= 1.5 || factor <= 0.8 ? 'at least ' : ''}${Math.round(difference / 10)}% ${factor > 1 ? 'longer' : 'shorter'} than`
  return (
    <p className="mb-4 text-sm text-[var(--brand-text-secondary)]">
      Prints here usually take {comparison} estimated (last {samples} prints). {used_for_planning ? 'ODIN plans with this.' : 'ODIN plans with the original estimates.'}
    </p>
  )
}
