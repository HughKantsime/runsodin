import { fetchAPI } from './client'

export type Choice = number | 'ignored'
export type ShopifyLine = { order_name: string; line_id: string; title: string | null; sku: string | null; quantity: number; variant_id: string | null }
type Mapping = { revision: string } & ({ variant_id: string; product_id: Choice } | { line_id: string; product_id: 'ignored' })
export const isCustomLine = (id: string) => id.startsWith('gid://shopify/LineItem/')
export type ShopifyStatus = {
  connected: boolean
  revision: string | null
  shop?: string
  company_wide?: boolean
  enabled?: boolean
  poll_minutes?: number
  last_success_at?: string | null
  next_attempt_at?: string | null
  error?: string | null
  mappings: Record<string, Choice>
  product_ids?: number[]
}
type Connection = {
  shop: string; client_id: string; client_secret: string; enabled: boolean; poll_minutes: number; expected_revision: string | null
}

export const shopify = {
  status: () => fetchAPI<ShopifyStatus>('/store-orders/shopify/status'),
  lines: () => fetchAPI<{ revision: string; lines: ShopifyLine[] }>('/store-orders/shopify/lines'),
  configure: (data: Connection) => fetchAPI<ShopifyStatus>('/store-orders/shopify/connection', { method: 'PUT', quiet: true, body: JSON.stringify(data) }),
  disconnect: (revision: string) => fetchAPI<ShopifyStatus>(`/store-orders/shopify/connection?${new URLSearchParams({ revision })}`, { method: 'DELETE' }),
  map: (data: Mapping) => fetchAPI<ShopifyStatus>('/store-orders/shopify/mapping', { method: 'PUT', body: JSON.stringify(data) }),
  unmap: (revision: string, id: string) => fetchAPI<ShopifyStatus>(`/store-orders/shopify/mapping?${new URLSearchParams({ revision, [isCustomLine(id) ? 'line_id' : 'variant_id']: id })}`, { method: 'DELETE' }),
  importNow: () => fetchAPI<{ imported: number }>('/store-orders/shopify/import', { method: 'POST', quiet: true }),
}
