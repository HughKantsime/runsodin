import { useState, type FormEvent } from 'react'
import { isCustomLine, shopify, type ShopifyLine, type ShopifyStatus } from '../../api/shopify'
import { canDo, getCurrentUser } from '../../permissions'

type Props = { products: { id: number; name: string }[]; onImported: () => void }
const input = 'block w-full min-w-0 rounded-md px-3 py-2 bg-[var(--brand-content-bg)] border border-[var(--brand-card-border)]'
const button = 'rounded-md border border-[var(--brand-card-border)] px-3 py-2 disabled:opacity-50 hover:bg-[var(--brand-content-bg)]'

export default function ShopifyOrders({ products, onImported }: Props) {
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
      setError(err instanceof Error ? err.message : 'Could not load Shopify orders. Try again.')
    } finally {
      setBusy(false)
    }
  }

  async function show(next: ShopifyStatus) {
    setStatus(next)
    setLines([])
    if (!next.connected) return
    const result = await shopify.lines()
    if (result.revision !== next.revision) throw new Error('Shopify settings changed. Refresh to see the latest choices.')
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
      Shopify orders (Experimental)
    </button>
    {open && <div className="mt-3 space-y-3" aria-busy={busy}>
      <p>ODIN reads paid, unfulfilled orders from the last 60 days. It never changes your store or saves customer contact details.</p>
      {error && <p role="alert" className="text-status-failed">{error}</p>}
      <div className="flex flex-wrap items-center gap-3">
        {status && <span>{status.shop || 'No store connected'}</span>}
        {revision && (canDo('orders.create') || (admin && user?.group_id === null)) &&
          <button className={button} disabled={busy} onClick={() => void run(async () => {
            const result = await shopify.importNow()
            setNotice(`${result.imported} ${result.imported === 1 ? 'order' : 'orders'} imported.`)
            onImported()
            await refresh()
          })}>Import now</button>}
        <button className={button} disabled={busy} onClick={() => void run(refresh)}>Refresh Shopify status</button>
        {admin && revision && <button className={button} disabled={busy} onClick={() => void run(async () => show(await shopify.disconnect(revision)))}>Disconnect Shopify</button>}
        <span role="status">{busy ? 'Working…' : notice}</span>
      </div>
      {status?.connected && <>
        <p>{status.last_success_at ? `Last successful sync ${new Date(status.last_success_at).toLocaleString()}` : 'No successful sync yet.'}
          {status.enabled ? ` · Checks every ${status.poll_minutes} minutes` : ' · Automatic checks off'}
          {status.enabled && status.next_attempt_at && ` · Next check ${new Date(status.next_attempt_at).toLocaleString()}`}</p>
        {status.error && !error && <p role="alert" className="text-status-failed">{status.error}</p>}
        {status.company_wide && <p>Automatic checks collect items for review. Use Import now to create company-wide orders.</p>}
      </>}
      {status && admin && <details key={revision} open={!revision}>
        <summary className="cursor-pointer font-medium">{revision ? 'Replace connection or change automatic checks' : 'Connect Shopify'}</summary>
        <p className="my-3">In Shopify’s Dev Dashboard, create an app for your own organization. Give it the read_orders scope, enable protected customer data Level 1 and install it on your store.</p>
        <form onSubmit={connect} className="grid grid-cols-3 items-end gap-3">
          <label>Shop domain<input className={input} name="shop" defaultValue={status.shop} placeholder="store.myshopify.com" required /></label>
          <label>Client ID<input className={input} type="password" name="client_id" autoComplete="off" required /></label>
          <label>Client secret<input className={input} type="password" name="client_secret" autoComplete="new-password" required /></label>
          <label><input type="checkbox" name="enabled" defaultChecked={status.enabled ?? true} /> Check automatically</label>
          <label>Minutes between checks<input className={input} type="number" name="poll_minutes" min="5" max="1440" defaultValue={status.poll_minutes ?? 15} required /></label>
          <button type="submit" className={button} disabled={busy}>{revision ? 'Verify and save connection' : 'Verify and connect'}</button>
        </form>
      </details>}
      {revision && status && <>
        <h3 className="font-medium">Items waiting for a choice ({waiting.length})</h3>
        {waiting.length > 0 && <p>Choose a product for each Shopify variant or mark it as “Not made here”. The next import creates orders when all items have a choice and at least one is made here.</p>}
        {waiting.some(line => !line.variant_id) && <p>Custom lines cannot be matched to a product. An administrator can mark each one as “Not made here”.</p>}
        <div className="max-h-80 space-y-2 overflow-auto">
          {waiting.map(line => <div key={revision + line.line_id} className="grid grid-cols-2 items-center gap-3">
            <span className="break-words">{line.order_name} · {line.quantity} × {line.variant_id ? line.title : 'Custom line'}{line.sku && ` · ${line.sku}`}</span>
            {admin && (!line.variant_id ?
              <button className={button} disabled={busy} onClick={() => void run(async () =>
                show(await shopify.map({ revision, line_id: line.line_id, product_id: 'ignored' })))}>Not made here</button> :
              <form className="flex gap-2" onSubmit={event => {
                event.preventDefault()
                const value = new FormData(event.currentTarget).get('product')
                void run(async () => show(await shopify.map({ revision, variant_id: line.variant_id!, product_id: value === 'ignored' ? value : Number(value) })))
              }}>
                <select className={input} name="product" aria-label={`Product for ${line.title} on ${line.order_name}`} required defaultValue="">
                  <option value="" disabled>Choose a product</option>
                  <option value="ignored">Not made here</option>
                  {choices.map(p => <option key={p.id} value={p.id}>{p.name}</option>)}
                </select>
                <button className={button} disabled={busy}>Save</button>
              </form>)}
          </div>)}
        </div>
        {Object.keys(status.mappings).length > 0 && <details>
          <summary className="cursor-pointer">Saved choices</summary>
          {Object.entries(status.mappings).map(([key, id]) => <div key={key} className="mt-2 flex items-center gap-3">
            {isCustomLine(key) ? 'Custom line' : 'Variant'} {key.split('/').pop()} · {id === 'ignored' ? 'Not made here' : choices.find(p => p.id === id)?.name ?? 'Product unavailable'}
            {admin && <button className={button} disabled={busy} onClick={() => void run(async () => show(await shopify.unmap(revision, key)))}>Remove choice</button>}
          </div>)}
        </details>}
      </>}
    </div>}
  </section>
}
