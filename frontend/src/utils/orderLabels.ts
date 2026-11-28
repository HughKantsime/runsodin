/** Shared display labels for order platforms and order statuses. Stored/API values do not change. */

export const ORDER_PLATFORMS = [
  'etsy',
  'amazon',
  'ebay',
  'direct',
  'wholesale',
  'show_ship_later',
  'other',
] as const

export const ORDER_STATUSES = [
  'pending',
  'in_progress',
  'partial',
  'fulfilled',
  'shipped',
  'cancelled',
] as const

const ORDER_PLATFORM_LABELS: Record<string, string> = {
  etsy: 'Etsy',
  amazon: 'Amazon',
  ebay: 'eBay',
  direct: 'Direct',
  wholesale: 'Wholesale',
  show_ship_later: 'Show ship later',
  other: 'Other',
}

const ORDER_STATUS_LABELS: Record<string, string> = {
  pending: 'Pending',
  in_progress: 'In progress',
  partial: 'Partial',
  fulfilled: 'Fulfilled',
  shipped: 'Shipped',
  cancelled: 'Cancelled',
}

/** Humanise a raw token into space-separated words with the first letter capitalised; never blank. */
export function humanizeOrderToken(value: string | null | undefined, fallback = 'Unknown'): string {
  const words = (value ?? '')
    .trim()
    .replace(/[_-]+/g, ' ')
    .replace(/\s+/g, ' ')
    .trim()
  if (!words) return fallback
  const lower = words.toLowerCase()
  return lower.charAt(0).toUpperCase() + lower.slice(1)
}

function orderLabel(labels: Record<string, string>, value: string | null | undefined): string {
  const key = (value ?? '').trim().toLowerCase()
  return Object.prototype.hasOwnProperty.call(labels, key) ? labels[key] : humanizeOrderToken(value)
}

export function orderPlatformLabel(platform: string | null | undefined): string {
  return orderLabel(ORDER_PLATFORM_LABELS, platform)
}

export function orderStatusLabel(status: string | null | undefined): string {
  return orderLabel(ORDER_STATUS_LABELS, status)
}
