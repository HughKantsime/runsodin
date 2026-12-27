import { useTranslation } from '../../contexts/I18nContext'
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
  const { t } = useTranslation()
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
    <p>{t('slicerSetup.private')}</p>
    <Input label={t('slicerSetup.preset_name')} value={parent} onChange={e => setParent(e.target.value)} />
    <Button variant="secondary" disabled={!parent.trim()} onClick={download}>{t('slicerSetup.download')}</Button>
    <p>{slicer === 'SuperSlicer' || slicer === 'PrusaSlicer'
      ? t('slicerSetup.bundle')
      : t('slicerSetup.configs')}</p>
  </div>
}

export default function ConnectSlicer({ user }: { user?: User }) {
  const { t } = useTranslation()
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
  const fleet = useQuery({ queryKey: ['printers', 'active', 'slicer', ...audience], queryFn: () => printers.list(true),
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
      setError(err instanceof Error ? err.message : t('slicerSetup.failed'))
    } finally { setPending(false) }
  }
  const form = created ? <section className="space-y-3">
    <h2>{t('slicerSetup.key')}</h2>
    <p>{t('slicerSetup.once')}</p>
    <code className="block break-all select-all rounded bg-[var(--brand-input-bg)] p-3">{created.token}</code>
    <div className="flex flex-wrap gap-2">
      <Button variant="secondary" onClick={async () => {
        try { await navigator.clipboard.writeText(created.token); setMessage(t('slicerSetup.copied')) }
        catch { setMessage(t('slicerSetup.manual')) }
      }}>{t('slicerSetup.copy')}</Button>
      <Link to="/account" className="self-center underline">{t('common.done')}</Link>
    </div>
    <p role="status">{message}</p>
    {slicer !== 'Cura' && verifiedDownloads[slicer] && <DownloadConnection
      slicer={slicer} address={address} token={created.token} id={created.id} />}
  </section> : <form onSubmit={create} className="space-y-3">
    <Select label={t('slicerSetup.arrival')} value={arrival} disabled={pending} onChange={e => setArrival(e.target.value as SlicerArrival)}>
      <option value="library">{t('apiToken.library')}</option>
      {canQueue && <option value="queue">{t('slicerSetup.queue')}</option>}
      {canReview && <option value="education">{t('slicerSetup.teacher')}</option>}
    </Select>
    {arrival === 'queue' && <>
      <Select label={t('slicerSetup.printer')} value={printer} disabled={pending} onChange={e => setPrinter(e.target.value)}>
        <option value="">{t('jobForm.any_printer')}</option>
        {fleet.data?.map(p => <option key={p.id} value={p.id}>{p.name}</option>)}
      </Select>
      {fleet.isError && <p role="alert">{t('slicerSetup.printers_failed')}</p>}
      <p>{t('slicerSetup.start')}</p>
    </>}
    {arrival === 'education' && <>
      <Select label={t('slicerSetup.center')} value={center} disabled={pending} onChange={e => setCenter(e.target.value)}>
        <option value="">{t('slicerSetup.select')}</option>
        {choices.map(c => <option key={c.id} value={c.id}>{c.name}</option>)}
      </Select>
      <p>{t('slicerSetup.submit')}</p>
      {centers.isError && <p role="alert">{t('slicerSetup.centers_failed')}</p>}
    </>}
    {eduLicense && capabilities.isError && <p role="alert">{t('slicerSetup.review_failed')}</p>}
    {error && <p role="alert">{error}</p>}
    <Button type="submit" disabled={!allowed} loading={pending}>{t('slicerSetup.create')}</Button>
  </form>
  return <div className="min-w-0 max-w-3xl p-4 md:p-6">
    <Link to="/account" className="underline">{t('nav.account')}</Link>
    <PageHeader title={t('slicerSetup.connect')} />
    <Card><div className="min-w-0 space-y-4 text-sm">
      <Select label={t('slicerSetup.slicer')} value={slicer} disabled={pending || !!created} onChange={e => setSlicer(e.target.value as Slicer)}>
        {slicers.map(name => <option key={name}>{name}</option>)}
      </Select>
      {phone && editable && <p>{t('slicerSetup.paste')}</p>}
      {slicer === 'Cura' ? <p>{t('slicerSetup.cura')}</p>
        : editable ? form
        : <p>{t('slicerSetup.permission')}</p>}
      <section className="space-y-2">
        <h2>{t('slicerSetup.setup', { slicer })}</h2>
        {slicer !== 'Cura' && <div>
          <p>{t('slicerSetup.address')}</p>
          <code className="block break-all select-all">{address}</code>
        </div>}
        <ol className="list-decimal space-y-1 pl-5">{setupSteps(slicer, t).map((step, index) => <li key={index}>{step}</li>)}</ol>
        {slicer !== 'Cura' && !verifiedDownloads[slicer] && <p>{t('slicerSetup.unverified', { slicer })}</p>}
      </section>
    </div></Card>
  </div>
}
