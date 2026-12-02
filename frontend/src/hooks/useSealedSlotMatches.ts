import { useEffect, useState } from 'react'
import { printers } from '../api'
import type { SealedSlotMatch } from '../api/printers'

export function sealedSpoolLabel(spool: SealedSlotMatch) {
  const color = spool.color_name || (spool.filament_color_hex && `#${spool.filament_color_hex}`)
  return [`#${spool.id}`, spool.filament_brand, spool.filament_name, color, spool.storage_location].filter(Boolean).join(' · ')
}

export function useSealedSlotMatches(printer: number, slot: number, open: boolean, observation: string) {
  const [result, setResult] = useState<{ key: string; matches: SealedSlotMatch[] } | null>(null)
  const key = `${printer}/${slot}/${observation}`
  useEffect(() => {
    setResult(null)
    if (!open) return
    let active = true
    async function load() {
      try {
        const matches = await printers.sealedMatches(printer, slot)
        if (active) setResult({ key, matches })
      } catch {
        // The ordinary picker remains available if suggestions cannot be loaded.
      }
    }
    void load()
    return () => { active = false }
  }, [open, printer, slot, key])
  return open && result?.key === key ? result.matches : []
}
