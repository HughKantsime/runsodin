import { createContext, useContext, type ReactNode } from 'react'
import { useQuery } from '@tanstack/react-query'
import { config } from '../api/system'
import { formatMoney } from '../utils/formatMoney'

export const DisplayCurrency = createContext<string | null>(null)

export function CurrencyProvider({ children }: { children: ReactNode }) {
  const query = useQuery({ queryKey: ['config'], queryFn: config.get, staleTime: 60000 })
  return <DisplayCurrency.Provider value={query.data?.currency ?? null}>{children}</DisplayCurrency.Provider>
}

export function useMoney(locale?: string) {
  const currency = useContext(DisplayCurrency)
  return (amount: unknown, fallback = 'Unknown', precision?: number | 'rate') =>
    formatMoney(amount, currency, precision, fallback, locale)
}
