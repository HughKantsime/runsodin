import { describe, expect, it } from 'vitest'
import { humanizeOrderToken, orderPlatformLabel, orderStatusLabel } from './orderLabels'

describe('orderLabels', () => {
  it('maps known order platforms to readable labels', () => {
    expect(orderPlatformLabel('etsy')).toBe('Etsy')
    expect(orderPlatformLabel('amazon')).toBe('Amazon')
    expect(orderPlatformLabel('ebay')).toBe('eBay')
    expect(orderPlatformLabel('Ebay')).toBe('eBay')
    expect(orderPlatformLabel('direct')).toBe('Direct')
    expect(orderPlatformLabel('wholesale')).toBe('Wholesale')
    expect(orderPlatformLabel('show_ship_later')).toBe('Show ship later')
    expect(orderPlatformLabel('Show_ship_later')).toBe('Show ship later')
    expect(orderPlatformLabel('other')).toBe('Other')
  })

  it('maps known order statuses to readable labels', () => {
    expect(orderStatusLabel('pending')).toBe('Pending')
    expect(orderStatusLabel('in_progress')).toBe('In progress')
    expect(orderStatusLabel('partial')).toBe('Partial')
    expect(orderStatusLabel('fulfilled')).toBe('Fulfilled')
    expect(orderStatusLabel('shipped')).toBe('Shipped')
    expect(orderStatusLabel('cancelled')).toBe('Cancelled')
  })

  it.each([
    ['__proto__', 'Proto'],
    ['constructor', 'Constructor'],
    ['toString', 'Tostring'],
  ])('humanises the unknown platform and status %s', (value, expected) => {
    expect(orderPlatformLabel(value)).toBe(expected)
    expect(orderStatusLabel(value)).toBe(expected)
  })

  it('falls back to humanised words for unknown values and never returns blank', () => {
    expect(orderPlatformLabel('local_craft_fair')).toBe('Local craft fair')
    expect(orderStatusLabel('awaiting_pickup')).toBe('Awaiting pickup')
    expect(humanizeOrderToken('__custom__status__')).toBe('Custom status')
    expect(orderPlatformLabel('')).toBe('Unknown')
    expect(orderPlatformLabel('___')).toBe('Unknown')
    expect(orderPlatformLabel(null)).toBe('Unknown')
    expect(orderStatusLabel(undefined)).toBe('Unknown')
  })
})
