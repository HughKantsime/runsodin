import { useId, useState } from 'react'
import { useQuery, useMutation, useQueryClient } from '@tanstack/react-query'
import { openCatalogue, type AddedCatalogueFilament } from '../../api/inventory'
import { materialLabel } from '../../utils/shared'

export default function OpenCatalogueSearch({ onSelect }: { onSelect: (entry: AddedCatalogueFilament) => void }) {
  const id = useId()
  const client = useQueryClient()
  const [query, setQuery] = useState('')
  const status = useQuery({ queryKey: ['open-catalogue'], queryFn: openCatalogue.status })
  const term = query.trim()
  const results = useQuery({
    queryKey: ['open-catalogue', 'search', term], queryFn: () => openCatalogue.search(term),
    enabled: status.data?.loaded === true && term.length > 0,
  })
  const add = useMutation({ mutationFn: openCatalogue.add, onSuccess: entry => {
    void client.invalidateQueries({ queryKey: ['filaments'] })
    setQuery('')
    onSelect(entry)
  } })
  if (!status.data?.loaded) return null
  return <div className="min-w-0 space-y-2">
    <label htmlFor={id}>Search the open filament catalogue</label>
    <input id={id} type="search" value={query} onChange={e => setQuery(e.target.value)}
      onKeyDown={e => { if (e.key === 'Enter') e.preventDefault() }}
      className="block w-full min-w-0 min-h-11 rounded-md border border-[var(--brand-card-border)] bg-[var(--brand-input-bg)] p-2" />
    {term && <ul className="max-h-60 overflow-y-auto">{results.data?.entries.map(entry =>
      <li key={entry.id}><button type="button" disabled={add.isPending}
        className="min-h-11 w-full break-words p-2 text-left hover:bg-[var(--brand-input-bg)]"
        onClick={() => add.mutate(entry.id)}>
        {entry.manufacturer} · {entry.name} · {materialLabel(entry.material)}
        {entry.net_weight_g != null && ` · ${entry.net_weight_g} g`}
        {entry.diameter_mm != null && ` · ${entry.diameter_mm} mm`}
      </button></li>)}</ul>}
    {term && results.data?.entries.length === 0 && <p>No matching filaments.</p>}
    {(results.error || add.error) && <p role="alert">{(results.error || add.error)?.message}</p>}
  </div>
}
