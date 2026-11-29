import { RfidMatchNotice } from './RfidMatchNotice'
import { useQuery } from '@tanstack/react-query'
import { spools } from '../../api/inventory'
import { useOrg } from '../../contexts/OrgContext'

export default function RfidOnboarding() {
  const { orgId } = useOrg()
  const { data: rolls = [], isLoading, isError, refetch } = useQuery({
    queryKey: ['rfid-onboarding', orgId], queryFn: () => spools.rfidOnboarding(orgId), refetchInterval: 3000,
  })
  return <section aria-label="Opened Bambu rolls" className="space-y-4">
    <h2 className="text-lg font-semibold">Opened Bambu rolls</h2>
    <p>Load each opened Bambu roll into any AMS slot, one at a time. Wait for it to appear here before loading the next roll. ODIN remembers rolls after you unload them.</p>
    <p role="status">{isLoading ? 'Checking for rolls…' : `${rolls.length} ${rolls.length === 1 ? 'roll' : 'rolls'} found`}</p>
    {isError && <p role="alert">Could not refresh the checklist. <button className="underline" onClick={() => refetch()}>Retry</button></p>}
    {!isLoading && !isError && rolls.length === 0 && <p>No RFID rolls found yet. Leave the first roll loaded until the printer reports it.</p>}
    <ul className="space-y-3">
      {rolls.map(roll => <li key={roll.spool_id} className="rounded-lg border border-[var(--border-default)] p-4">
        <span aria-label="Recorded">✓ </span>
        <strong>Spool #{roll.spool_id} · {roll.filament_name} · {roll.color_name || 'Color not named'}</strong>
        <p>{({ bound: 'Bound to existing inventory', created: 'Created in inventory', identified: 'Identified in inventory', merged: 'Merged into existing inventory' })[roll.outcome]}{roll.printer_id != null && ` · Printer #${roll.printer_id}, slot ${roll.slot}`}</p>
        <RfidMatchNotice roll={roll} />
      </li>)}
    </ul>
  </section>
}
