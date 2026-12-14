import { fetchAPI } from './client'

export interface ExperimentalActionsResult {
  printer_id: number
  support_level: 'supported' | 'experimental' | 'unsupported' | null
  experimental_actions_enabled: boolean
  experimental_send_jobs?: boolean
}

export const printerSupport = {
  setExperimentalActions: (id: number, enabled: boolean, setting: 'enabled' | 'send_jobs' = 'enabled') =>
    fetchAPI<ExperimentalActionsResult>(`/printers/${id}/experimental-actions`, { method: 'PUT', body: JSON.stringify({ [setting]: enabled }) }),
}
