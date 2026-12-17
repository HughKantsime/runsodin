import { requestMessage } from '../../i18n/requestError'
import { useTranslation } from '../../contexts/I18nContext'
import { useEffect, useId, useState } from 'react'
import { useQuery, useMutation, useQueryClient } from '@tanstack/react-query'
import { openCatalogue, type AddedCatalogueFilament } from '../../api/inventory'
import { materialLabel } from '../../utils/shared'

export default function OpenCatalogueSearch({ onSelect }: { onSelect: (entry: AddedCatalogueFilament) => void }) {
  const { t } = useTranslation()
  const id = useId()
  const client = useQueryClient()
  const [query, setQuery] = useState('')
  const status = useQuery({ queryKey: ['open-catalogue'], queryFn: openCatalogue.status })
  const term = query.trim()
  const [debouncedTerm, setDebouncedTerm] = useState('')
  useEffect(() => {
    const timer = setTimeout(() => setDebouncedTerm(term), 250)
    return () => clearTimeout(timer)
  }, [term])
  const current = term.length > 0 && term === debouncedTerm
  const results = useQuery({
    queryKey: ['open-catalogue', 'search', debouncedTerm], queryFn: () => openCatalogue.search(debouncedTerm),
    enabled: status.data?.loaded === true && current,
  })
  const add = useMutation({ mutationFn: openCatalogue.add, onSuccess: entry => {
    void client.invalidateQueries({ queryKey: ['filaments'] })
    setQuery('')
    onSelect(entry)
  } })
  const error = add.error ?? (current ? results.error : null)
  if (!status.data?.loaded) return null
  return <div className="min-w-0 space-y-2">
    <label htmlFor={id}>{t('filament.search')}</label>
    <input id={id} type="search" value={query} onChange={e => setQuery(e.target.value)}
      onKeyDown={e => { if (e.key === 'Enter') e.preventDefault() }}
      className="block w-full min-w-0 min-h-11 rounded-md border border-[var(--brand-card-border)] bg-[var(--brand-input-bg)] p-2" />
    {current && <ul className="max-h-60 overflow-y-auto">{results.data?.entries.map(entry =>
      <li key={entry.id}><button type="button" disabled={add.isPending}
        className="min-h-11 w-full break-words p-2 text-left hover:bg-[var(--brand-input-bg)]"
        onClick={() => add.mutate(entry.id)}>
        {entry.manufacturer} · {entry.name} · {materialLabel(entry.material)}
        {entry.net_weight_g != null && ` · ${entry.net_weight_g} g`}
        {entry.diameter_mm != null && ` · ${entry.diameter_mm} mm`}
      </button></li>)}</ul>}
    {current && results.data?.entries.length === 0 && <p>{t('filament.none')}</p>}
    {error && <p role="alert">{requestMessage(error, t)}</p>}
  </div>
}
