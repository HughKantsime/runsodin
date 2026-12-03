import { fetchAPI } from './client'

export interface Band { start: string; end: string; price: number }
export interface TariffInputs { weekday: Band[]; weekend: Band[]; g_co2e_per_kwh: number | null }
export interface EnergyTariff extends TariffInputs {
  zone: string
  zone_source: string
  has_carbon_history: boolean
  weekly_average: { electricity_rate: number; energy_cost_per_kwh: number }
}

export const tariffQuery = {
  queryKey: ['energy-tariff'],
  queryFn: () => fetchAPI<EnergyTariff>('/settings/energy-tariff'),
  staleTime: 60000,
}

export function saveTariff(data: Partial<TariffInputs>) {
  return fetchAPI<EnergyTariff>('/settings/energy-tariff', { method: 'PUT', body: JSON.stringify(data) })
}

export function hasTimePrices(data?: EnergyTariff) {
  return (Array.isArray(data?.weekday) && data.weekday.length > 0)
    || (Array.isArray(data?.weekend) && data.weekend.length > 0)
}
