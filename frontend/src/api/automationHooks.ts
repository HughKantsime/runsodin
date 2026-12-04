import { fetchAPI } from './client'

export interface AutomationHook {
  id: number
  name: string
  events: string[]
  target_url: string
  is_enabled: boolean
  disabled_reason: string | null
  last_delivery_at: string | null
}

export interface Delivery {
  id: number
  event: string
  status: string
  attempts: number
  last_status_code: number | null
  last_error: string | null
  created_at: string
  next_attempt_at: string | null
  delivered_at: string | null
}

const scopeQuery = (orgId: number | null) => orgId ? `?org_id=${orgId}` : ''
export const automationHooks = {
  list: (orgId: number | null) => fetchAPI<AutomationHook[]>('/automation/hooks' + scopeQuery(orgId)),
  events: () => fetchAPI<{ event: string; label: string }[]>('/automation/events'),
  create: (orgId: number | null, data: { name?: string; target_url: string; events: string[] }) =>
    fetchAPI<{ id: number; secret: string }>('/automation/hooks' + scopeQuery(orgId), { method: 'POST', body: JSON.stringify(data) }),
  enable: (id: number, enabled: boolean) => fetchAPI<AutomationHook>(`/automation/hooks/${id}`, { method: 'PATCH', body: JSON.stringify({ is_enabled: enabled }) }),
  remove: (id: number) => fetchAPI<void>(`/automation/hooks/${id}`, { method: 'DELETE' }),
  test: (id: number) => fetchAPI<{ id: number }>(`/automation/hooks/${id}/test`, { method: 'POST' }),
  history: (id: number) => fetchAPI<Delivery[]>(`/automation/hooks/${id}/deliveries`),
  settings: () => fetchAPI<{ allow_private: boolean }>('/automation/settings'),
  setPrivate: (allow_private: boolean) => fetchAPI('/automation/settings', { method: 'PUT', body: JSON.stringify({ allow_private }) }),
}
