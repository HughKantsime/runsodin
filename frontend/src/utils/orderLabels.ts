import { english } from '../i18n/translate'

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

export function isOrderInProduction(status: string): boolean {
  return status === 'in_progress' || status === 'partial'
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

export function orderPlatformLabel(platform: string | null | undefined, t = english): string {
  const labels: Record<string, string> = {
    etsy: 'Etsy', amazon: 'Amazon', ebay: 'eBay', direct: t('order.direct'),
    wholesale: t('order.wholesale'), show_ship_later: t('order.show'), other: t('order.other'),
  }
  const key = (platform ?? '').trim().toLowerCase()
  return Object.prototype.hasOwnProperty.call(labels, key) ? labels[key] :
    t.locale === 'en' ? humanizeOrderToken(platform) : platform || t('common.unknown')
}

export function orderStatusLabel(status: string | null | undefined, t = english): string {
  const labels: Record<string, string> = {
    pending: t('orders.pending'), in_progress: t('order.progress_status'), partial: t('order.partial'),
    fulfilled: t('orders.fulfilled'), shipped: t('orders.shipped'), cancelled: t('order.cancelled'),
  }
  const key = (status ?? '').trim().toLowerCase()
  if (Object.prototype.hasOwnProperty.call(labels, key)) return labels[key]
  return t.locale === 'en' ? humanizeOrderToken(status) : status || t('common.unknown')
}
