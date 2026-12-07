import { useEffect, useState, type FormEvent } from 'react'
import { budgets, type MonthlyBudget } from '../../api/auth'
import { orgs } from '../../api/organizations'
import { formatMoney } from '../../utils/formatMoney'
import { Button } from '../ui'

type Mode = MonthlyBudget['mode']
function readBudget(orgId: number | null, ownScope: boolean) {
  return ownScope || orgId === null ? budgets.current() : budgets.forOrganization(orgId)
}

function BudgetEditor({ orgId, ownScope }: { orgId: number | null; ownScope: boolean }) {
  const [usage, setUsage] = useState<MonthlyBudget | null>(null)
  const [amount, setAmount] = useState('')
  const [mode, setMode] = useState<Mode>('warn')
  const [saving, setSaving] = useState(false)
  const [feedback, setFeedback] = useState('')

  useEffect(() => {
    let active = true
    async function load() {
      const initial = await readBudget(orgId, ownScope)
      if (active) {
        setUsage(initial)
        setAmount(initial.amount?.toString() ?? '')
        setMode(initial.mode)
      }
    }
    load().catch(e => { if (active) setFeedback(e.message) })
    return () => { active = false }
  }, [orgId, ownScope])

  const editable = ownScope ? usage?.can_edit === true : true

  async function save(event: FormEvent) {
    event.preventDefault()
    if (!editable) return
    setSaving(true)
    setFeedback('')
    const fields = { budget_amount: amount === '' ? null : Number(amount), budget_mode: mode }
    try {
      if (orgId === null) await budgets.saveUnscoped(fields)
      else await orgs.updateSettings(orgId, fields)
      setUsage(await readBudget(orgId, ownScope))
      setFeedback('Monthly budget saved.')
    } catch (e) {
      setFeedback(e instanceof Error ? e.message : 'Could not save the budget.')
    } finally {
      setSaving(false)
    }
  }

  return <>
    {usage && <form onSubmit={save} className="space-y-3">
      <label className="block">Monthly amount {usage.currency && `(${usage.currency})`}
        <input className="input ml-2" type="number" step="any" min="0" placeholder="No budget"
          disabled={!editable} value={amount} onChange={e => setAmount(e.target.value)} />
      </label>
      <label className="block">When a print goes over budget
        <select className="input ml-2" disabled={!editable} value={mode} onChange={e => setMode(e.target.value as Mode)}>
          <option value="warn">Warn and allow the print</option>
          <option value="block">Block the print</option>
        </select>
      </label>
      <p>Prints with no estimated cost (for example from an uploaded file) are not counted and are never blocked.</p>
      <div className="space-y-1">
        <p>This month · Spent {formatMoney(usage.spent, usage.currency)} · Reserved {formatMoney(usage.reserved, usage.currency)} · Remaining {formatMoney(usage.remaining, usage.currency, undefined, 'No limit')}</p>
        {usage.amount !== null && <div className="flex h-2 overflow-hidden rounded bg-[var(--brand-card-border)]"
          role="meter" aria-label="Monthly budget used" aria-valuemin={0} aria-valuemax={usage.amount}
          aria-valuenow={Math.min(usage.amount, usage.spent + usage.reserved)}>
          <span className="shrink-0 bg-[var(--brand-primary)]" style={{ width: `${Math.min(100, 100 * usage.spent / usage.amount)}%` }} />
          <span className="bg-[var(--brand-primary)] opacity-50 shrink-0" style={{ width: `${Math.min(100, 100 * usage.reserved / usage.amount)}%` }} />
        </div>}
        {usage.unpriced_jobs > 0 && <p>{usage.unpriced_jobs === 1 ? '1 print has no cost and is' : `${usage.unpriced_jobs} prints have no cost and are`} not counted.</p>}
      </div>
      {editable && <Button type="submit" disabled={saving}>Save budget</Button>}
    </form>}
    {feedback && <p role="status">{feedback}</p>}
  </>
}

export default function BudgetCard({ groupId }: { groupId: number | null }) {
  const [selectedOrg, setSelectedOrg] = useState<number | null>(null)
  const orgId = groupId ?? selectedOrg
  const [choices, setChoices] = useState<{ id: number; name: string }[]>([])
  const [error, setError] = useState('')
  useEffect(() => {
    if (groupId === null) orgs.list().then(setChoices).catch(e => setError(e.message))
  }, [groupId])
  return <section aria-label="Budget" className="mb-6 space-y-3 rounded border border-[var(--brand-card-border)] p-4">
    <h3 className="text-lg font-semibold">Budget</h3>
    {groupId === null && <label className="block">Budget for
      <select className="input ml-2" value={orgId ?? ''} onChange={e => setSelectedOrg(e.target.value ? Number(e.target.value) : null)}>
        <option value="">Prints without an organisation</option>
        {choices.map(org => <option key={org.id} value={org.id}>{org.name}</option>)}
      </select>
    </label>}
    {error && <p role="alert">{error}</p>}
    <BudgetEditor key={orgId ?? 'unscoped'} orgId={orgId} ownScope={orgId === groupId} />
  </section>
}
