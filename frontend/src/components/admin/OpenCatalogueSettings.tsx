import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { openCatalogue } from '../../api/inventory'
import { Button } from '../ui'

export default function OpenCatalogueSettings() {
  const client = useQueryClient()
  const status = useQuery({ queryKey: ['open-catalogue'], queryFn: openCatalogue.status })
  const change = useMutation({
    mutationFn: (action: File | 'download' | 'remove') => {
      if (action === 'download') return openCatalogue.download()
      if (action === 'remove') return openCatalogue.remove()
      if (action.size > 16 * 1024 * 1024) throw new Error('Choose a catalogue file of 16 MB or less.')
      return openCatalogue.upload(action)
    },
    onSuccess: () => client.invalidateQueries({ queryKey: ['open-catalogue'] }),
  })
  const header = status.data
  return <section className="min-w-0 space-y-3 border-t border-[var(--brand-card-border)] pt-4">
    <h2 className="text-lg font-semibold">Open filament catalogue</h2>
    <p>SpoolmanDB, MIT licence</p>
    {header && <p aria-live="polite">{header.loaded === true
      ? `${header.entry_count} ${header.entry_count === 1 ? 'entry' : 'entries'} · ${header.source === 'upload' ? 'Uploaded' : 'Downloaded'} ${new Date(header.loaded_at).toLocaleString()}`
      : header.corrupt ? 'The stored catalogue could not be read. Load it again.' : 'No catalogue loaded.'}</p>}
    <label className="block">Upload filaments.json
      <input type="file" accept=".json,application/json" disabled={change.isPending}
        className="block min-h-11 w-full min-w-0 file:min-h-11"
        onChange={e => {
          const file = e.target.files?.[0]
          e.target.value = ''
          if (file) change.mutate(file)
        }} />
    </label>
    {header?.download_allowed && <div>
      <Button className="min-h-11" disabled={change.isPending} onClick={() => change.mutate('download')}>Download from SpoolmanDB</Button>
      <p>Contacts donkie.github.io once. Nothing about your farm is sent.</p>
    </div>}
    {header?.loaded && <Button className="min-h-11" disabled={change.isPending} onClick={() => change.mutate('remove')}>Remove</Button>}
    {change.isPending && <p role="status">Updating catalogue…</p>}
    {(change.error || status.error) && <p role="alert">{(change.error || status.error)?.message}</p>}
  </section>
}
