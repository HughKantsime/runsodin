import { fetchAPI } from './client'
import type { AttendedHoursConfig } from './system'

export interface AvailabilityValue {
  enabled: boolean
  runs_past_end: boolean
  weekly: AttendedHoursConfig['weekly']
}

export interface AvailabilityResponse extends AvailabilityValue {
  timezone: string
  licensed: boolean
}

export const printerAvailability = {
  get: (id: number) => fetchAPI<AvailabilityResponse>(`/printers/${id}/availability`),
  put: (id: number, data: AvailabilityValue) => fetchAPI<AvailabilityResponse>(`/printers/${id}/availability`, {
    method: 'PUT', body: JSON.stringify(data), quiet: true,
  }),
}
