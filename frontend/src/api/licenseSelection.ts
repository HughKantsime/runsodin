import { fetchAPI } from './client'

export interface Selection {
  revision: number
  rollout_enabled: boolean
  enforcing: boolean
  printers: number[]
  users: number[]
  allowance: { printers: number | null; users: number | null }
  recovery_user_id: number | null
  exempt_attempts: Record<string, { kind: string }>
}

export const licenseSelection = {
  get: () => fetchAPI<Selection>('/license/selection', { quiet: true }),
  save: (printers: number[], users: number[], expected_revision: number, confirmed_printers?: number[]) =>
    fetchAPI<Selection>('/license/selection', {
      method: 'PUT', quiet: true, body: JSON.stringify({ printers, users, expected_revision, confirmed_printers }),
    }),
}
