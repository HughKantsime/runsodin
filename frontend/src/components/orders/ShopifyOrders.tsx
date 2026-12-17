import { useTranslation } from '../../contexts/I18nContext'
import { useState, type FormEvent } from 'react'
import { isCustomLine, shopify, type ShopifyLine, type ShopifyStatus } from '../../api/shopify'
import { canDo, getCurrentUser } from '../../permissions'

type Props = { products: { id: number; name: string }[]; onImported: () => void }
const input = 'block w-full min-w-0 rounded-md px-3 py-2 bg-[var(--brand-content-bg)] border border-[var(--brand-card-border)]'
const button = 'rounded-md border border-[var(--brand-card-border)] px-3 py-2 disabled:opacity-50 hover:bg-[var(--brand-content-bg)]'

export default function ShopifyOrders({ products, onImported }: Props) {
  const { t } = useTranslation()
  const [open, setOpen] = useState(false)
  const [busy, setBusy] = useState(false)
  const [status, setStatus] = useState<ShopifyStatus | null>(null)
  const [lines, setLines] = useState<ShopifyLine[]>([])
  const [error, setError] = useState('')
  const [notice, setNotice] = useState('')
  const user = getCurrentUser()
  const admin = user?.role === 'admin' && (user.group_id === null || canDo('orders.shopify_manage'))
  const revision = status?.revision

  async function run(operation: () => Promise<void>) {
    if (busy) return
    setBusy(true)
    setError('')
    setNotice('')
    try {
      await operation()
    } catch (err) {
      setError(err instanceof Error ? err.message : t('shopify.could_not_load_shopify_orders'))
    } finally {
      setBusy(false)
    }
  }

  async function show(next: ShopifyStatus) {
    setStatus(next)
    setLines([])
    if (!next.connected) return
    const result = await shopify.lines()
    if (result.revision !== next.revision) throw new Error(t('shopify.shopify_settings_changed_refresh_to'))
    setLines(result.lines)
  }
  const refresh = async () => show(await shopify.status())

  function connect(event: FormEvent<HTMLFormElement>) {
    event.preventDefault()
    const form = new FormData(event.currentTarget)
    event.currentTarget.reset()
    void run(async () => show(await shopify.configure({
      shop: String(form.get('shop')).trim(), client_id: String(form.get('client_id')),
      client_secret: String(form.get('client_secret')), expected_revision: revision ?? null,
      enabled: form.has('enabled'), poll_minutes: Number(form.get('poll_minutes')),
    })))
  }

  const waiting = lines.filter(line => !status?.mappings[line.variant_id ?? line.line_id])
  const choices = products.filter(product => status?.product_ids?.includes(product.id))

  return <section className="hidden lg:block mb-5 rounded-md border border-[var(--brand-card-border)] bg-[var(--brand-card-bg)] p-4 text-sm">
    <button type="button" className="font-medium text-[var(--brand-primary)]" aria-expanded={open} disabled={busy}
      onClick={() => { setOpen(!open); setStatus(null); setLines([]); if (!open) void run(refresh) }}>
      {t('shopify.shopify_orders_experimental')}
    </button>
    {open && <div className="mt-3 space-y-3" aria-busy={busy}>
      <p>{t('shopify.odin_reads_paid_unfulfilled_orders')}</p>
      {error && <p role="alert" className="text-status-failed">{error}</p>}
      <div className="flex flex-wrap items-center gap-3">
        {status && <span>{status.shop || t('shopify.no_store_connected')}</span>}
        {revision && (canDo('orders.create') || (admin && user?.group_id === null)) &&
          <button className={button} disabled={busy} onClick={() => void run(async () => {
            const result = await shopify.importNow()
            setNotice(t('shopify.imported', { count: result.imported }))
            onImported()
            await refresh()
          })}>{t('shopify.import_now')}</button>}
        <button className={button} disabled={busy} onClick={() => void run(refresh)}>{t('shopify.refresh_shopify_status')}</button>
        {admin && revision && <button className={button} disabled={busy} onClick={() => void run(async () => show(await shopify.disconnect(revision)))}>{t('shopify.disconnect_shopify')}</button>}
        <span role="status">{busy ? t('piece.working') : notice}</span>
      </div>
      {status?.connected && <>
        <p>{status.last_success_at ? t('shopify.last_successful_sync', { value: new Date(status.last_success_at).toLocaleString() }) : t('shopify.no_successful_sync_yet')}
          {status.enabled ? t('shopify.poll', { count: status.poll_minutes }) : t('shopify.automatic_checks_off')}
          {status.enabled && status.next_attempt_at && t('shopify.next_check', { value: new Date(status.next_attempt_at).toLocaleString() })}</p>
        {status.error && !error && <p role="alert" className="text-status-failed">{status.error}</p>}
        {status.company_wide && <p>{t('shopify.automatic_checks_collect_items_for')}</p>}
      </>}
      {status && admin && <details key={revision} open={!revision}>
        <summary className="cursor-pointer font-medium">{revision ? t('shopify.replace_connection_or_change_automatic') : t('shopify.connect_shopify')}</summary>
        <p className="my-3">{t('shopify.in_shopify_s_dev_dashboard')}</p>
        <form onSubmit={connect} className="grid grid-cols-3 items-end gap-3">
          <label>{t('shopify.shop_domain')}<input className={input} name="shop" defaultValue={status.shop} placeholder="store.myshopify.com" required /></label>
          <label>{t('shopify.client_id')}<input className={input} type="password" name="client_id" autoComplete="off" required /></label>
          <label>{t('shopify.client_secret')}<input className={input} type="password" name="client_secret" autoComplete="new-password" required /></label>
          <label><input type="checkbox" name="enabled" defaultChecked={status.enabled ?? true} /> {t('shopify.check_automatically')}</label>
          <label>{t('shopify.minutes_between_checks')}<input className={input} type="number" name="poll_minutes" min="5" max="1440" defaultValue={status.poll_minutes ?? 15} required /></label>
          <button type="submit" className={button} disabled={busy}>{revision ? t('shopify.verify_and_save_connection') : t('shopify.verify_and_connect')}</button>
        </form>
      </details>}
      {revision && status && <>
        <h3 className="font-medium">{t('shopify.items_waiting_for_a_choice', { length: waiting.length })}</h3>
        {waiting.length > 0 && <p>{t('shopify.choose_a_product_for_each')}</p>}
        {waiting.some(line => !line.variant_id) && <p>{t('shopify.custom_lines_cannot_be_matched')}</p>}
        <div className="max-h-80 space-y-2 overflow-auto">
          {waiting.map(line => <div key={revision + line.line_id} className="grid grid-cols-2 items-center gap-3">
            <span className="break-words">{line.order_name} · {line.quantity} × {line.variant_id ? line.title : t('shopify.custom_line')}{line.sku && ` · ${line.sku}`}</span>
            {admin && (!line.variant_id ?
              <button className={button} disabled={busy} onClick={() => void run(async () =>
                show(await shopify.map({ revision, line_id: line.line_id, product_id: 'ignored' })))}>{t('shopify.not_made_here')}</button> :
              <form className="flex gap-2" onSubmit={event => {
                event.preventDefault()
                const value = new FormData(event.currentTarget).get('product')
                void run(async () => show(await shopify.map({ revision, variant_id: line.variant_id!, product_id: value === 'ignored' ? value : Number(value) })))
              }}>
                <select className={input} name="product" aria-label={t('shopify.product_for_on', { title: line.title, order_name: line.order_name })} required defaultValue="">
                  <option value="" disabled>{t('shopify.choose_a_product')}</option>
                  <option value="ignored">{t('shopify.not_made_here')}</option>
                  {choices.map(p => <option key={p.id} value={p.id}>{p.name}</option>)}
                </select>
                <button className={button} disabled={busy}>{t('common.save')}</button>
              </form>)}
          </div>)}
        </div>
        {Object.keys(status.mappings).length > 0 && <details>
          <summary className="cursor-pointer">{t('shopify.saved_choices')}</summary>
          {Object.entries(status.mappings).map(([key, id]) => <div key={key} className="mt-2 flex items-center gap-3">
            {isCustomLine(key) ? t('shopify.custom_line') : t('shopify.variant')} {key.split('/').pop()} · {id === 'ignored' ? t('shopify.not_made_here') : choices.find(p => p.id === id)?.name ?? t('shopify.product_unavailable')}
            {admin && <button className={button} disabled={busy} onClick={() => void run(async () => show(await shopify.unmap(revision, key)))}>{t('shopify.remove_choice')}</button>}
          </div>)}
        </details>}
      </>}
    </div>}
  </section>
}
