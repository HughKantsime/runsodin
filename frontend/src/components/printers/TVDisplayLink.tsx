import { useState, type FormEvent } from 'react'
import { apiTokens } from '../../api'
import { useTranslation } from '../../contexts/I18nContext'
import { getCurrentUser } from '../../permissions'
import Modal from '../ui/Modal'

export default function TVDisplayLink() {
  const { t } = useTranslation()
  const [open, setOpen] = useState(false)
  const role = getCurrentUser()?.role
  if (role !== 'admin' && role !== 'operator') return null
  return <>
    <button type="button" className="rounded-md px-3 py-2 text-sm font-medium bg-[var(--brand-surface)]"
      onClick={() => setOpen(true)}>{t('tvLink.create')}</button>
    {open && <LinkDialog close={() => setOpen(false)} />}
  </>
}

function LinkDialog({ close }: { close: () => void }) {
  const { t } = useTranslation()
  const [link, setLink] = useState('')
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState('')
  const [copied, setCopied] = useState(false)
  const field = 'block mt-1 w-full rounded border border-[var(--brand-card-border)] bg-[var(--brand-input-bg)] px-3 py-2'
  const action = 'rounded px-3 py-2 bg-[var(--brand-primary)] text-[var(--brand-on-primary)] disabled:opacity-50'
  async function create(event: FormEvent<HTMLFormElement>) {
    event.preventDefault()
    const form = new FormData(event.currentTarget)
    const name = String(form.get('name')).trim()
    if (!name || busy) return
    setBusy(true)
    setError('')
    try {
      const scopes = form.has('cameras') ? ['display:tv', 'display:cameras'] : ['display:tv']
      const result = await apiTokens.create({ name, scopes, expires_days: Number(form.get('days')) })
      setLink(window.location.origin + '/tv#display=' + encodeURIComponent(result.token))
    } catch {
      setError(t('tvLink.failed'))
    } finally {
      setBusy(false)
    }
  }
  async function copy() {
    try {
      await navigator.clipboard.writeText(link)
      setError('')
      setCopied(true)
    } catch {
      setError(t('tvLink.manual'))
    }
  }
  return <Modal isOpen onClose={close} title={t('tvLink.create')}>
    {link ? <div className="space-y-4">
      <p>{t('tvLink.once')}</p>
      <textarea aria-label={t('tvLink.kind')} className={field} readOnly rows={4} value={link} onFocus={e => e.target.select()} />
      {window.location.protocol === 'http:' && <p className="text-sm">{t('tvLink.unencrypted')}</p>}
      <div className="flex justify-end gap-3">
        <button type="button" onClick={close}>{t('common.close')}</button>
        <button type="button" className={action} onClick={copy}>{copied ? t('tvLink.copied') : t('codes.copy')}</button>
      </div>
    </div> : <form onSubmit={create} className="space-y-4 text-sm">
      <label className="block">{t('tvLink.name')}<input className={field} required name="name" maxLength={100} pattern=".*\S.*" /></label>
      <label className="block">{t('tvLink.days')}<input className={field} required name="days" type="number" defaultValue={90} min={1} max={365} /></label>
      <label className="flex items-center gap-2"><input type="checkbox" role="switch" name="cameras" />{t('tvLink.cameras')}</label>
      <p>{t('tvLink.notice')}</p>
      <div className="flex justify-end gap-3">
        <button type="button" onClick={close}>{t('common.cancel')}</button>
        <button type="submit" className={action} disabled={busy}>{t('tvLink.create')}</button>
      </div>
    </form>}
    {error && <p role="alert" className="mt-3">{error}</p>}
  </Modal>
}
