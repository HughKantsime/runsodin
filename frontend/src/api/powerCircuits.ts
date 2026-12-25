import { fetchAPI } from './client'

export type CircuitInput = {
  name: string
  limit_watts: number
  printers: { printer_id: number; print_watts: number }[]
}
export type Circuit = Omit<CircuitInput, 'printers'> & {
  id: number
  load_now_watts: number
  printers: (CircuitInput['printers'][number] & { name: string; printing_now: boolean })[]
}

export const powerCircuits = {
  list: () => fetchAPI<Circuit[]>('/power-circuits'),
  add: (value: CircuitInput) => fetchAPI('/power-circuits', {
    method: 'POST', body: JSON.stringify(value), quiet: true,
  }),
  edit: (id: number, value: CircuitInput) => fetchAPI(`/power-circuits/${id}`, {
    method: 'PUT', body: JSON.stringify(value), quiet: true,
  }),
  remove: (id: number) => fetchAPI(`/power-circuits/${id}`, { method: 'DELETE', quiet: true }),
}
