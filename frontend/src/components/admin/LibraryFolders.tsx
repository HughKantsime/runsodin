import { useState } from 'react'
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { FolderOpen } from 'lucide-react'
import { libraryFolders, type LibraryFolder } from '../../api/libraryFolders'
import { orgs } from '../../api/organizations'
import { useLicense } from '../../LicenseContext'
import { getCurrentUser } from '../../permissions'
import { Button, Card, Modal } from '../ui'

const guide = <a className="underline" href="https://github.com/HughKantsime/runsodin/blob/main/docs/LIBRARY_FOLDERS.md"
  target="_blank" rel="noopener noreferrer">See the guide</a>
const field = 'block w-full rounded-md border border-[var(--brand-card-border)] bg-[var(--brand-input-bg)] p-2 mt-1'
const blank = { name: '', relpath: '', org_id: null, excludes: [], id: 0, online: false }

export default function LibraryFolders() {
  const user = getCurrentUser()
  const license = useLicense()
  if (user?.role !== 'admin' || user.group_id != null || license.loading || license.tier === 'education') return null
  return <FolderSettings chooseOrg={license.hasFeature('user_groups')} />
}

function FolderSettings({ chooseOrg }: { chooseOrg: boolean }) {
  const client = useQueryClient()
  const [draft, setDraft] = useState<LibraryFolder>()
  const [removing, setRemoving] = useState<LibraryFolder>()
  const list = useQuery({ queryKey: ['library-folders', 'settings'], queryFn: libraryFolders.list, retry: false, refetchInterval: 60000 })
  const organizations = useQuery({ queryKey: ['orgs'], queryFn: orgs.list, enabled: chooseOrg && !!list.data?.configured })
  const change = useMutation({
    mutationFn: (row: LibraryFolder) => {
      if (removing) return libraryFolders.remove(row.id)
      const { name, relpath, org_id, excludes } = row
      const settings = { name, relpath, org_id, excludes: excludes.filter(Boolean) }
      return row.id ? libraryFolders.update(row.id, settings) : libraryFolders.create(settings)
    },
    onSuccess: () => {
      setDraft(undefined)
      setRemoving(undefined)
      client.invalidateQueries({ queryKey: ['library-folders'] })
      client.invalidateQueries({ queryKey: ['library-folder-entries'] })
    },
    retry: false,
  })
  const busy = change.isPending
  return <Card padding="lg" className="mb-4 space-y-3 text-sm md:mb-6 [overflow-wrap:anywhere]">
    <h2 className="flex items-center gap-2 font-display text-lg font-semibold">
      <FolderOpen size={18} aria-hidden="true" className="text-[var(--brand-primary)]" /> Library folders
    </h2>
    {list.isLoading && <p role="status">Checking folders…</p>}
    {list.isError && <p role="alert">Could not check folders. <Button variant="secondary" onClick={() => list.refetch()}>Try again</Button></p>}
    {list.data && (!list.data.configured ? <p>No library folder is mounted. {guide}.</p> : <>
      <p>Choose which folders people can browse on the Upload page. {guide}.</p>
      {!list.data.folders.length && <p>No folders added yet.</p>}
      <ul className="divide-y divide-[var(--brand-card-border)]">
        {list.data.folders.map(row => <li key={row.id} className="flex flex-wrap items-center justify-between gap-2 py-3">
          <div className="min-w-0">
            <strong>{row.name}</strong> · {row.online ? 'Online' : 'Offline. Check the mount.'}
            <p>{row.relpath || 'Mounted folder'} · {row.org_id == null ? 'All organizations'
              : organizations.data?.find(o => o.id === row.org_id)?.name ?? `Organization ${row.org_id}`}</p>
            {row.warning && <p role="alert">{row.warning}</p>}
          </div>
          <div className="flex gap-2">
            <Button variant="secondary" disabled={!!draft || busy} aria-label={`Edit ${row.name}`}
              onClick={() => { change.reset(); setDraft(row) }}>Edit</Button>
            <Button variant="danger" disabled={!!draft || busy} aria-label={`Remove ${row.name}`}
              onClick={() => { change.reset(); setRemoving(row) }}>Remove</Button>
          </div>
        </li>)}
      </ul>
      {!draft ? <Button disabled={busy} onClick={() => { change.reset(); setDraft(blank) }}>Add folder</Button>
        : <form className="space-y-3" onSubmit={event => { event.preventDefault(); change.mutate(draft) }}>
          <fieldset className="min-w-0 space-y-3" disabled={busy}>
            <legend className="font-semibold">{draft.id ? 'Edit folder' : 'Add folder'}</legend>
            <label className="block">Folder name<input className={field} autoFocus required maxLength={80} value={draft.name}
              onChange={event => setDraft({ ...draft, name: event.target.value })} /></label>
            <label className="block">Path inside the mount (leave blank for the whole folder)
              <input className={field} value={draft.relpath} onChange={event => setDraft({ ...draft, relpath: event.target.value })} /></label>
            {chooseOrg && <label className="block">Organization
              <select className={field} value={draft.org_id ?? ''} onChange={event => setDraft({ ...draft, org_id: Number(event.target.value) || null })}>
                <option value="">All organizations</option>
                {organizations.data?.map(org => <option key={org.id} value={org.id}>{org.name}</option>)}
              </select>
            </label>}
            {organizations.isError && <p role="alert">Could not load organizations.</p>}
            <label className="block">Exclude patterns (one per line, up to 50)
              <textarea className={field} placeholder="*.old.3mf" value={draft.excludes.join('\n')}
                onChange={event => setDraft({ ...draft, excludes: event.target.value.split('\n') })} /></label>
            <div className="flex flex-wrap gap-2">
              <Button type="submit" disabled={!draft.name.trim() || (chooseOrg && !organizations.data)}>Save folder</Button>
              <Button variant="secondary" type="button" onClick={() => { change.reset(); setDraft(undefined) }}>Cancel</Button>
            </div>
          </fieldset>
        </form>}
      {change.isError && !removing && <p role="alert">{change.error.message}</p>}
      {change.isSuccess && <p role="status">Library folders updated.</p>}
      {removing && <Modal isOpen alert title="Remove folder?" size="sm" onClose={() => { if (!busy) setRemoving(undefined) }}>
        <p>Stop showing “{removing.name}” on the Upload page? Original files and copies in ODIN will stay where they are.</p>
        {change.isError && <p role="alert">{change.error.message}</p>}
        <div className="mt-4 flex flex-wrap justify-end gap-2">
          <Button variant="secondary" disabled={busy} onClick={() => { change.reset(); setRemoving(undefined) }}>Cancel</Button>
          <Button variant="danger" disabled={busy} onClick={() => change.mutate(removing)}>Remove folder</Button>
        </div>
      </Modal>}
    </>)}
  </Card>
}
