import { useState } from 'react'
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { saveTariff, tariffQuery, type EnergyTariff } from '../../api/energyTariff'
import { Button } from '../ui'

const days = { weekday: 'Monday to Friday', weekend: 'Saturday and Sunday' } as const
type Day = keyof typeof days
type BandInput = { start: string; end: string; price: string }
const clockTimes = Array.from({ length: 49 }, (_, i) => String(Math.floor(i / 2)).padStart(2, '0') + (i % 2 ? ':30' : ':00'))
const field = 'w-full min-w-0 rounded-md border border-[var(--brand-card-border)] bg-[var(--brand-input-bg)] p-2'

function hasEditorFields(data: EnergyTariff | undefined): data is EnergyTariff {
  return typeof data?.zone === 'string'
    && (data.g_co2e_per_kwh === null || Number.isFinite(data.g_co2e_per_kwh))
    && (Object.keys(days) as Day[]).every(day => Array.isArray(data[day]) && data[day].every(band =>
      typeof band?.start === 'string' && typeof band.end === 'string' && Number.isFinite(band.price)))
}

function BandTable({ day, rows, onChange }: { day: Day; rows: BandInput[]; onChange: (rows: BandInput[]) => void }) {
  const title = days[day]
  const change = (index: number, key: keyof BandInput, value: string) =>
    onChange(rows.map((row, i) => i === index ? { ...row, [key]: value } : row))
  return <div className="my-4">
    <table aria-label={title} className="block w-full sm:table sm:table-fixed">
      <caption className="block text-left font-medium sm:table-caption">{title}</caption>
      <thead className="sr-only sm:not-sr-only sm:table-header-group"><tr>
        {['Start', 'End', 'Price per kWh', ''].map(label => <th key={label} scope="col" className="text-left">{label || <span className="sr-only">Actions</span>}</th>)}
      </tr></thead>
      <tbody className="block sm:table-row-group">{rows.map((row, index) => <tr key={index} className="block py-2 sm:table-row">
        {(['start', 'end'] as const).map(key => <td key={key} className="block p-1 sm:table-cell">
          <label><span className="sm:sr-only">{key === 'start' ? 'Start' : 'End'}</span>
            <select className={field} aria-label={`${title} band ${index + 1} ${key}`} value={row[key]} onChange={e => change(index, key, e.target.value)}>
              {(key === 'start' ? clockTimes.slice(0, -1) : clockTimes.slice(1)).map(time => <option key={time}>{time}</option>)}
            </select></label>
        </td>)}
        <td className="block p-1 sm:table-cell"><label><span className="sm:sr-only">Price per kWh</span>
          <input type="number" required min="0" max="1000" step="any" className={field} value={row.price}
            aria-label={`${title} band ${index + 1} price per kWh`} onChange={e => change(index, 'price', e.target.value)} /></label></td>
        <td className="block p-1 sm:table-cell"><Button type="button" aria-label={`Remove ${title} band ${index + 1}`}
          onClick={() => onChange(rows.filter((_, i) => index !== i))}>Remove</Button></td>
      </tr>)}</tbody>
    </table>
    <Button type="button" disabled={rows.length >= 6} aria-label={`Add ${title} band`}
      onClick={() => onChange([...rows, { start: '07:00', end: '23:00', price: '' }])}>Add band</Button>
  </div>
}

function Editor({ data }: { data: EnergyTariff }) {
  const client = useQueryClient()
  const initial = (day: Day) => data[day].map(row => ({ ...row, price: String(row.price) }))
  const [rows, setRows] = useState(() => ({ weekday: initial('weekday'), weekend: initial('weekend') }))
  const [intensity, setIntensity] = useState(String(data.g_co2e_per_kwh ?? ''))
  const bandsChanged = (Object.keys(days) as Day[]).some(day => JSON.stringify(rows[day]) !== JSON.stringify(initial(day)))
  const carbon = intensity === '' ? null : Number(intensity)
  const mutation = useMutation({
    mutationFn: saveTariff,
    onSuccess(saved) {
      client.setQueryData(tariffQuery.queryKey, saved)
      client.invalidateQueries({ queryKey: ['job-cost'] })
      client.invalidateQueries({ queryKey: ['energy-jobs'] })
    },
  })
  const bands = (day: Day) => rows[day].map(row => ({ ...row, price: Number(row.price) }))
  return <form onSubmit={e => {
    e.preventDefault()
    mutation.mutate({ ...(bandsChanged && { weekday: bands('weekday'), weekend: bands('weekend') }),
      ...(carbon !== data.g_co2e_per_kwh && { g_co2e_per_kwh: carbon }) })
  }}>
    <p>Farm time zone: {data.zone}</p>
    <p>Any other time uses your flat price.</p>
    <fieldset disabled={mutation.isPending}>
      {(Object.keys(days) as Day[]).map(day => <BandTable key={day} day={day} rows={rows[day]}
        onChange={value => setRows(previous => ({ ...previous, [day]: value }))} />)}
      <label className="block">Grid carbon intensity (g CO2e per kWh)
        <input type="number" className={field + ' block max-w-xs'} min="0" max="5000" step="any" value={intensity}
          aria-describedby="grid-carbon-help" onChange={e => setIntensity(e.target.value)} /></label>
      <p id="grid-carbon-help" className="mb-3">Leave empty to hide carbon figures for future prints.</p>
      <Button type="submit" disabled={!bandsChanged && carbon === data.g_co2e_per_kwh}>Save electricity and carbon settings</Button>
    </fieldset>
    {mutation.isError && <p role="alert">{mutation.error.message}</p>}
  </form>
}

export default function EnergyTariffSetting() {
  const query = useQuery(tariffQuery)
  return <section className="bg-[var(--brand-card-bg)] rounded-md border border-[var(--brand-card-border)] p-4 md:p-6 mb-4">
    <h2 className="text-lg font-display font-semibold">Electricity prices and carbon</h2>
    {query.isPending ? <p role="status">Loading electricity settings…</p>
      : query.isSuccess && hasEditorFields(query.data)
        ? <Editor key={JSON.stringify([query.data.weekday, query.data.weekend, query.data.g_co2e_per_kwh])} data={query.data} />
        : <p role="alert">Electricity prices could not be loaded. <Button variant="secondary" type="button" onClick={() => query.refetch()}>Retry</Button></p>}
  </section>
}
