import { useState } from 'react'
import { Link } from 'react-router-dom'
import { useQuery } from '@tanstack/react-query'
import { apiTokens, education, printers } from '../../api'
import { Button, Card, Input, PageHeader, Select } from '../../components/ui'
import { useMediaQuery } from '../../hooks/useMediaQuery'
import { useLicense } from '../../LicenseContext'
import { canDo } from '../../permissions'
import type { SlicerArrival, User } from '../../types'
import { connectionFile, setupSteps, slicerCentersQuery, slicers, verifiedDownloads, type Slicer, type DownloadSlicer } from './slicerConnection'

function DownloadConnection({ slicer, address, token, id }: { slicer: DownloadSlicer; address: string; token: string; id: number }) {
  const [parent, setParent] = useState('')
  const download = () => {
    const file = connectionFile(slicer, address, token, parent.trim(), id)
    const url = URL.createObjectURL(new Blob([file.content], { type: file.type }))
    const link = document.createElement('a')
    link.href = url
    link.download = file.filename
    link.click()
    setTimeout(() => URL.revokeObjectURL(url), 0)
  }
  return <div className="space-y-3">
    <p>A connection file contains your API key. Keep it private.</p>
    <Input label="Installed printer preset name" value={parent} onChange={e => setParent(e.target.value)} />
    <Button variant="secondary" disabled={!parent.trim()} onClick={download}>Download connection file</Button>
    <p>{slicer === 'SuperSlicer' || slicer === 'PrusaSlicer'
      ? 'In the File menu, choose Import, then Import Config Bundle.'
      : 'Use Import Configs and select the downloaded printer preset.'}</p>
  </div>
}

export default function ConnectSlicer({ user }: { user?: User }) {
  const phone = useMediaQuery('(max-width: 639px)')
  const [slicer, setSlicer] = useState<Slicer>('OrcaSlicer')
  const [arrival, setArrival] = useState<SlicerArrival>('library')
  const [printer, setPrinter] = useState('')
  const [center, setCenter] = useState('')
  const [created, setCreated] = useState<{ token: string; id: number } | null>(null)
  const [pending, setPending] = useState(false)
  const [message, setMessage] = useState('')
  const [error, setError] = useState('')
  const license = useLicense()
  const canUpload = canDo('upload.upload')
  const canQueue = canDo('jobs.submit')
  const editable = !!user && canUpload && slicer !== 'Cura'
  const address = new URL(import.meta.env.BASE_URL.replace(/\/$/, '') + '/slicer', document.baseURI).href
  const audience = [user?.id, user?.role, user?.group_id]
  const eduLicense = license.valid && license.tier === 'education'
  const capabilities = useQuery({ queryKey: ['slicer-capabilities', ...audience], queryFn: education.capabilities,
    enabled: editable && eduLicense && !created })
  const grants = capabilities.data
  const canReview = eduLicense && grants?.education_enabled && grants.student && grants.student_cost_center_ids.length > 0
  const centers = useQuery({ ...slicerCentersQuery(user),
    enabled: editable && !!canReview && arrival === 'education' && !created })
  const choices = centers.data?.filter(c => c.active && grants?.student_cost_center_ids.includes(c.id)) ?? []
  const fleet = useQuery({ queryKey: ['slicer-printers', ...audience], queryFn: () => printers.list(true),
    enabled: editable && canQueue && arrival === 'queue' && !created })
  const allowed = arrival === 'library'
    || (arrival === 'queue' && canQueue && (!printer || fleet.data?.some(p => String(p.id) === printer)))
    || (arrival === 'education' && canReview && choices.some(c => String(c.id) === center))
  const create = async (event: React.FormEvent) => {
    event.preventDefault()
    if (!editable || !allowed || pending || created) return
    setPending(true)
    setError('')
    try {
      const { token, id } = await apiTokens.create({ name: slicer, scopes: ['submit:slicer'], arrival,
        ...(arrival === 'queue' && printer && { printer_id: Number(printer) }),
        ...(arrival === 'education' && { cost_center_id: Number(center) }),
      })
      setCreated({ token, id })
    } catch (err) {
      setError(err instanceof Error ? err.message : 'Unable to create the slicer key. Try again.')
    } finally { setPending(false) }
  }
  const form = created ? <section className="space-y-3">
    <h2>Your API key</h2>
    <p>Copy this key now. It’s shown only once.</p>
    <code className="block break-all select-all rounded bg-[var(--brand-input-bg)] p-3">{created.token}</code>
    <div className="flex flex-wrap gap-2">
      <Button variant="secondary" onClick={async () => {
        try { await navigator.clipboard.writeText(created.token); setMessage('Key copied.') }
        catch { setMessage('Select the key and copy it manually.') }
      }}>Copy key</Button>
      <Link to="/account" className="self-center underline">Done</Link>
    </div>
    <p role="status">{message}</p>
    {slicer !== 'Cura' && verifiedDownloads[slicer] && <DownloadConnection
      slicer={slicer} address={address} token={created.token} id={created.id} />}
  </section> : <form onSubmit={create} className="space-y-3">
    <Select label="When a file arrives" value={arrival} disabled={pending} onChange={e => setArrival(e.target.value as SlicerArrival)}>
      <option value="library">Save to library</option>
      {canQueue && <option value="queue">Add to print queue</option>}
      {canReview && <option value="education">Send to teacher for review</option>}
    </Select>
    {arrival === 'queue' && <>
      <Select label="Printer (optional)" value={printer} disabled={pending} onChange={e => setPrinter(e.target.value)}>
        <option value="">Any printer</option>
        {fleet.data?.map(p => <option key={p.id} value={p.id}>{p.name}</option>)}
      </Select>
      {fleet.isError && <p role="alert">Couldn’t load your printers. You can still choose Any printer.</p>}
      <p>Upload holds the job in the queue. Upload and print requests a start under your usual approval and printer settings.</p>
    </>}
    {arrival === 'education' && <>
      <Select label="Cost center" value={center} disabled={pending} onChange={e => setCenter(e.target.value)}>
        <option value="">Choose a cost center</option>
        {choices.map(c => <option key={c.id} value={c.id}>{c.name}</option>)}
      </Select>
      <p>Send a sliced 3MF file for teacher review.</p>
      {centers.isError && <p role="alert">Couldn’t load your cost centers. Reopen this page to try again.</p>}
    </>}
    {eduLicense && capabilities.isError && <p role="alert">Couldn’t check your access to teacher review. Reopen this page to try again.</p>}
    {error && <p role="alert">{error}</p>}
    <Button type="submit" disabled={!allowed} loading={pending}>Create slicer key</Button>
  </form>
  return <div className="min-w-0 max-w-3xl p-4 md:p-6">
    <Link to="/account" className="underline">Account</Link>
    <PageHeader title="Connect a slicer" />
    <Card><div className="min-w-0 space-y-4 text-sm">
      <Select label="Slicer" value={slicer} disabled={pending || !!created} onChange={e => setSlicer(e.target.value as Slicer)}>
        {slicers.map(name => <option key={name}>{name}</option>)}
      </Select>
      {phone && editable && <p>Paste the key into the slicer on your computer.</p>}
      {slicer === 'Cura' ? <p>Cura’s OctoPrint Connection plugin needs a connection check that ODIN doesn’t support yet.</p>
        : editable ? form
        : <p>Ask an administrator for permission to upload files before creating a slicer key.</p>}
      <section className="space-y-2">
        <h2>Set up {slicer}</h2>
        {slicer !== 'Cura' && <div>
          <p>Host address</p>
          <code className="block break-all select-all">{address}</code>
        </div>}
        <ol className="list-decimal space-y-1 pl-5">{setupSteps(slicer).map(step => <li key={step}>{step}</li>)}</ol>
        {slicer !== 'Cura' && !verifiedDownloads[slicer] && <p>Connection file not yet verified in {slicer}. Use the steps above.</p>}
      </section>
    </div></Card>
  </div>
}
