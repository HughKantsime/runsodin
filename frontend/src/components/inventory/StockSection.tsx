import { useState, type ReactNode } from 'react'

export default function StockSection({ section, title, count, children }: {
  section: string; title: string; count?: number; children: ReactNode
}) {
  const key = 'odin-spools-' + section
  const [open, setOpen] = useState(() => {
    try { return localStorage.getItem(key) === 'open' } catch { return false }
  })
  return <details className="mb-3" open={open} onToggle={event => {
    const expanded = event.currentTarget.open
    setOpen(expanded)
    try { localStorage.setItem(key, expanded ? 'open' : 'closed') } catch { /* Storage is optional. */ }
  }}>
    <summary className="cursor-pointer text-sm font-medium py-2">{title} ({count ?? '…'})</summary>
    {children}
  </details>
}
