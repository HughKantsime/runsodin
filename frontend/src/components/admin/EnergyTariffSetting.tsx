import { useTranslation } from '../../contexts/I18nContext'
import { useState } from 'react'
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { saveTariff, tariffQuery, type EnergyTariff } from '../../api/energyTariff'
import { Button } from '../ui'

const days = ['weekday', 'weekend'] as const
type Day = typeof days[number]
type BandInput = { start: string; end: string; price: string }
const clockTimes = Array.from({ length: 49 }, (_, i) => String(Math.floor(i / 2)).padStart(2, '0') + (i % 2 ? ':30' : ':00'))
const field = 'w-full min-w-0 rounded-md border border-[var(--brand-card-border)] bg-[var(--brand-input-bg)] p-2'

function hasEditorFields(data: EnergyTariff | undefined): data is EnergyTariff {
  return typeof data?.zone === 'string'
    && (data.g_co2e_per_kwh === null || Number.isFinite(data.g_co2e_per_kwh))
    && days.every(day => Array.isArray(data[day]) && data[day].every(band =>
      typeof band?.start === 'string' && typeof band.end === 'string' && Number.isFinite(band.price)))
}

function BandTable({ day, rows, onChange }: { day: Day; rows: BandInput[]; onChange: (rows: BandInput[]) => void }) {
  const { t } = useTranslation()
  const title = day === 'weekday' ? t('farmConfig.monday_to_friday') : t('farmConfig.saturday_and_sunday')
  const change = (index: number, key: keyof BandInput, value: string) =>
    onChange(rows.map((row, i) => i === index ? { ...row, [key]: value } : row))
  return <div className="my-4">
    <table aria-label={title} className="block w-full sm:table sm:table-fixed">
      <caption className="block text-left font-medium sm:table-caption">{title}</caption>
      <thead className="sr-only sm:not-sr-only sm:table-header-group"><tr>
        {[t('jobTime.start'), t('jobTime.end'), t('farmConfig.price_per_kwh'), ''].map((label, index) => <th key={index} scope="col" className="text-left">{label || <span className="sr-only">{t('common.actions')}</span>}</th>)}
      </tr></thead>
      <tbody className="block sm:table-row-group">{rows.map((row, index) => <tr key={index} className="block py-2 sm:table-row">
        {(['start', 'end'] as const).map(key => <td key={key} className="block p-1 sm:table-cell">
          <label><span className="sm:sr-only">{key === 'start' ? t('jobTime.start') : t('jobTime.end')}</span>
            <select className={field} aria-label={key === 'start' ? t('farmConfig.title_band_index_start', { title, index: index + 1 }) : t('farmConfig.title_band_index_end', { title, index: index + 1 })} value={row[key]} onChange={e => change(index, key, e.target.value)}>
              {(key === 'start' ? clockTimes.slice(0, -1) : clockTimes.slice(1)).map(time => <option key={time}>{time}</option>)}
            </select></label>
        </td>)}
        <td className="block p-1 sm:table-cell"><label><span className="sm:sr-only">{t('farmConfig.price_per_kwh')}</span>
          <input type="number" required min="0" max="1000" step="any" className={field} value={row.price}
            aria-label={t('farmConfig.title_band_index_price_per_kwh', { title, index: index + 1 })} onChange={e => change(index, 'price', e.target.value)} /></label></td>
        <td className="block p-1 sm:table-cell"><Button type="button" aria-label={t('farmConfig.remove_title_band_index', { title, index: index + 1 })}
          onClick={() => onChange(rows.filter((_, i) => index !== i))}>{t('common.remove')}</Button></td>
      </tr>)}</tbody>
    </table>
    <Button type="button" disabled={rows.length >= 6} aria-label={t('farmConfig.add_title_band', { title })}
      onClick={() => onChange([...rows, { start: '07:00', end: '23:00', price: '' }])}>{t('farmConfig.add_band')}</Button>
  </div>
}

function Editor({ data }: { data: EnergyTariff }) {
  const { t } = useTranslation()
  const client = useQueryClient()
  const initial = (day: Day) => data[day].map(row => ({ ...row, price: String(row.price) }))
  const [rows, setRows] = useState(() => ({ weekday: initial('weekday'), weekend: initial('weekend') }))
  const [intensity, setIntensity] = useState(String(data.g_co2e_per_kwh ?? ''))
  const bandsChanged = days.some(day => JSON.stringify(rows[day]) !== JSON.stringify(initial(day)))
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
    <p>{t('farmConfig.farm_time_zone_zone', { zone: data.zone })}</p>
    <p>{t('farmConfig.any_other_time_uses_your_flat_price')}</p>
    <fieldset disabled={mutation.isPending}>
      {days.map(day => <BandTable key={day} day={day} rows={rows[day]}
        onChange={value => setRows(previous => ({ ...previous, [day]: value }))} />)}
      <label className="block">{t('farmConfig.grid_carbon_intensity_g_co2e_per_kwh')}
        <input type="number" className={field + ' block max-w-xs'} min="0" max="5000" step="any" value={intensity}
          aria-describedby="grid-carbon-help" onChange={e => setIntensity(e.target.value)} /></label>
      <p id="grid-carbon-help" className="mb-3">{t('farmConfig.leave_empty_to_hide_carbon_figures_for')}</p>
      <Button type="submit" disabled={!bandsChanged && carbon === data.g_co2e_per_kwh}>{t('farmConfig.save_electricity_and_carbon_settings')}</Button>
    </fieldset>
    {mutation.isError && <p role="alert">{mutation.error.message}</p>}
  </form>
}

export default function EnergyTariffSetting() {
  const { t } = useTranslation()
  const query = useQuery(tariffQuery)
  return <section className="bg-[var(--brand-card-bg)] rounded-md border border-[var(--brand-card-border)] p-4 md:p-6 mb-4">
    <h2 className="text-lg font-display font-semibold">{t('farmConfig.electricity_prices_and_carbon')}</h2>
    {query.isPending ? <p role="status">{t('farmConfig.loading_electricity_settings')}</p>
      : query.isSuccess && hasEditorFields(query.data)
        ? <Editor key={JSON.stringify([query.data.weekday, query.data.weekend, query.data.g_co2e_per_kwh])} data={query.data} />
        : <p role="alert">{t('farmConfig.electricity_prices_could_not_be_loaded')} <Button variant="secondary" type="button" onClick={() => query.refetch()}>{t('common.retry')}</Button></p>}
  </section>
}
