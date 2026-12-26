import { fetchAPI } from './client'
import type {
  Organization,
  OrgCreate,
  OrgUpdate,
  OrgSettings,
  Group,
  GroupCreate,
  GroupUpdate,
} from '../types'

// Organizations
export const orgs = {
  list: (): Promise<Organization[]> => fetchAPI('/orgs'),
  create: (data: OrgCreate): Promise<{ id: number; name: string; status: 'ok' }> => fetchAPI('/orgs', { method: 'POST', body: JSON.stringify(data) }),
  update: (id: number, data: OrgUpdate): Promise<Organization> => fetchAPI(`/orgs/${id}`, { method: 'PATCH', body: JSON.stringify(data) }),
  delete: (id: number): Promise<{ status: 'ok' }> => fetchAPI(`/orgs/${id}`, { method: 'DELETE' }),
  memberCandidates: (orgId: number): Promise<{ id: number; username: string }[]> => fetchAPI(`/orgs/${orgId}/member-candidates`),
  addMember: (orgId: number, userId: number): Promise<{ status: 'ok' }> => fetchAPI(`/orgs/${orgId}/members`, {
    method: 'POST', body: JSON.stringify({ user_id: userId })
  }),
  assignPrinter: (orgId: number, printerId: number): Promise<{ status: 'ok' }> => fetchAPI(`/orgs/${orgId}/printers`, {
    method: 'POST', body: JSON.stringify({ printer_id: printerId })
  }),
  getSettings: (orgId: number): Promise<OrgSettings> => fetchAPI(`/orgs/${orgId}/settings`),
  updateSettings: (orgId: number, data: OrgSettings): Promise<OrgSettings> => fetchAPI(`/orgs/${orgId}/settings`, {
    method: 'PUT', body: JSON.stringify(data)
  }),
}

// ============== Groups (Education/Enterprise) ==============
export const groups = {
  list: (): Promise<Group[]> => fetchAPI('/groups'),
  get: (id: number): Promise<Group> => fetchAPI(`/groups/${id}`),
  create: (data: GroupCreate): Promise<{ status: 'created'; id: number }> => fetchAPI('/groups', { method: 'POST', body: JSON.stringify(data) }),
  update: (id: number, data: GroupUpdate): Promise<{ status: 'updated' }> => fetchAPI(`/groups/${id}`, { method: 'PATCH', body: JSON.stringify(data) }),
  delete: (id: number): Promise<{ status: 'deleted' }> => fetchAPI(`/groups/${id}`, { method: 'DELETE' }),
}
