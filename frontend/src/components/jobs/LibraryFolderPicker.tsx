import { useRef, useState } from 'react'
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { FolderOpen } from 'lucide-react'
import { libraryFolders, type LibraryFolder } from '../../api/libraryFolders'
import { useLicense } from '../../LicenseContext'
import { canDo, getCurrentUser } from '../../permissions'
import { formatSize } from '../../utils/shared'
import { Button, Modal } from '../ui'

interface Props {
  disabled: boolean
  targetPrinter: string
  onAdded: (result: unknown) => void
}

export default function LibraryFolderPicker({ disabled, targetPrinter, onAdded }: Props) {
  const [open, setOpen] = useState(false)
  const license = useLicense()
  const user = getCurrentUser()
  const enabled = !license.loading && license.tier !== 'education' && canDo('upload.upload')
  const list = useQuery({
    queryKey: ['library-folders', user?.id, user?.group_id], queryFn: libraryFolders.list, enabled, retry: false,
  })
  if (!enabled) return null
  if (list.isError) return <p role="alert" className="mt-3 text-sm">Could not check library folders.{' '}
    <Button size="sm" variant="secondary" onClick={() => list.refetch()}>Try again</Button></p>
  const sources = list.data?.folders
  if (!sources?.length) return null
  return <div className="mt-4 text-center">
    <Button variant="secondary" icon={FolderOpen} disabled={disabled || !!targetPrinter} onClick={() => setOpen(true)}>
      Choose from a library folder
    </Button>
    {targetPrinter && <p className="mt-2 text-sm">Select “Any compatible printer” to add from a folder.</p>}
    {open && <FolderDialog sources={sources} close={() => setOpen(false)} onAdded={onAdded} />}
  </div>
}

export function FolderDialog({ sources, close, onAdded }: {
  sources: LibraryFolder[]; close: () => void; onAdded: Props['onAdded']
}) {
  const client = useQueryClient()
  const license = useLicense()
  const trail = useRef<HTMLElement>(null)
  const [folderId, setFolderId] = useState(sources[0].id)
  const [path, setPath] = useState('')
  const [page, setPage] = useState(1)
  const source = sources.find(row => row.id === folderId)
  const online = !!source?.online
  const listing = useQuery({
    queryKey: ['library-folder-entries', getCurrentUser()?.id, folderId, path, page],
    queryFn: () => libraryFolders.browse(folderId, path, page), enabled: online, retry: false, gcTime: 0,
  })
  const add = useMutation({
    mutationFn: (file: string) => libraryFolders.add(folderId, file), retry: false,
    onSuccess: result => { close(); onAdded(result) },
  })
  function move(next: string, nextPage = 1) {
    add.reset()
    setPath(next)
    setPage(nextPage)
    trail.current?.focus()
  }
  const crumbs = path ? path.split('/') : []
  const data = listing.data
  return <Modal isOpen onClose={() => { if (!add.isPending) close() }} title="Choose a print file" size="xl">
    <div className="space-y-3 text-left text-sm [overflow-wrap:anywhere]">
      <p>ODIN saves a copy in your library.</p>
      {license.hasFeature('controlled_parts') && <p>Files you add are not marked controlled.</p>}
      <label className="block">Library folder
        <select value={folderId} disabled={add.isPending} className="mt-1 block w-full rounded-md border border-[var(--brand-card-border)] bg-[var(--brand-input-bg)] p-2"
          onChange={event => { setFolderId(Number(event.target.value)); move('') }}>
          {sources.map(s => <option key={s.id} value={s.id}>{s.name}</option>)}
        </select>
      </label>
      <nav ref={trail} tabIndex={-1} aria-label="Folder path" className="flex min-w-0 flex-wrap items-center gap-2">
        {['Top folder', ...crumbs].map((part, i) => <span key={i} className="min-w-0">
          {i > 0 && <span aria-hidden="true"> / </span>}
          {i === crumbs.length ? <span aria-current="page">{part}</span>
            : <button className="underline" disabled={add.isPending} onClick={() => move(crumbs.slice(0, i).join('/'))}>{part}</button>}
        </span>)}
      </nav>
      {add.isPending && <p role="status">Adding a copy…</p>}
      {add.isError && <p role="alert">{add.error.message}</p>}
      {!online ? <div><p role="alert">Offline. Check the mount.</p>
        <Button variant="secondary" onClick={() => client.invalidateQueries({ queryKey: ['library-folders'] })}>Try again</Button></div>
        : listing.isLoading ? <p role="status">Loading folder…</p>
        : listing.isError ? <p role="alert">{listing.error.message} <Button variant="secondary" onClick={() => listing.refetch()}>Try again</Button></p>
        : data && <>
          {data.truncated && <p role="status">This folder is large. Only the first 10,000 entries were checked.</p>}
          {!data.entries.length && <p role="status">No folders or supported files here.</p>}
          <ul className="divide-y divide-[var(--brand-card-border)]">
            {data.entries.map(entry => <li key={entry.path} className="flex items-center justify-between gap-3 py-3">
              <div className="min-w-0">
                {entry.folder ? <button disabled={add.isPending} className="max-w-full text-left font-medium underline"
                  onClick={() => move(entry.path)}><FolderOpen size={16} className="mr-2 inline" aria-hidden="true" />{entry.name}</button>
                  : <strong>{entry.name}</strong>}
                <p className="mt-1 text-xs text-[var(--brand-text-secondary)]">
                  {!entry.folder && formatSize(entry.size / 1048576) + ' · '}{new Date(entry.mtime_ns / 1e6).toLocaleString()}
                </p>
                {entry.library && <p>{entry.library.state === 'same' ? 'In library' : 'Changed since you added it'}</p>}
              </div>
              {!entry.folder && entry.library?.state !== 'same' && <Button className="shrink-0" disabled={add.isPending}
                aria-label={`Add ${entry.name}`} onClick={() => { trail.current?.focus(); add.mutate(entry.path) }}>Add</Button>}
            </li>)}
          </ul>
          {(page > 1 || data.total > 200) && <div className="flex flex-wrap items-center justify-between gap-2">
            <Button variant="secondary" disabled={page === 1 || add.isPending} onClick={() => move(path, page - 1)}>Previous</Button>
            <span role="status">Page {page}</span>
            <Button variant="secondary" disabled={page * 200 >= data.total || add.isPending} onClick={() => move(path, page + 1)}>Next</Button>
          </div>}
        </>}
    </div>
  </Modal>
}
