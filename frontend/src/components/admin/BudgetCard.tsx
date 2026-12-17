import { useTranslation } from '../../contexts/I18nContext'
import { useEffect, useState, type FormEvent } from 'react'
import { budgets, type MonthlyBudget } from '../../api/auth'
import { orgs } from '../../api/organizations'
import { formatMoney } from '../../utils/formatMoney'
import { Button, Input, Select } from '../ui'

type Mode = MonthlyBudget['mode']
function readBudget(orgId: number | null, ownScope: boolean) {
  return ownScope || orgId === null ? budgets.current() : budgets.forOrganization(orgId)
}

function BudgetEditor({ orgId, ownScope }: { orgId: number | null; ownScope: boolean }) {
  const { t } = useTranslation()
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
      setFeedback(t('budgetCard.monthly_budget_saved'))
    } catch (e) {
      setFeedback(e instanceof Error ? e.message : t('budgetCard.could_not_save_the_budget'))
    } finally {
      setSaving(false)
    }
  }

  return <>
    {usage && <form onSubmit={save} className="space-y-3">
      <Input label={usage.currency ? t('budgetCard.monthly_amount_currency', { currency: usage.currency }) : t('budgetCard.monthly_amount')} type="number" step="any" min="0" placeholder={t('budgetCard.no_budget')}
        disabled={!editable} value={amount} onChange={e => setAmount(e.target.value)} />
      <Select label={t('budgetCard.when_a_print_goes_over_budget')} disabled={!editable} value={mode} onChange={e => setMode(e.target.value as Mode)}>
        <option value="warn">{t('budgetCard.warn_and_allow_the_print')}</option>
        <option value="block">{t('budgetCard.block_the_print')}</option>
      </Select>
      <p>{t('budgetCard.prints_with_no_estimated_cost_for_example')}</p>
      <div className="space-y-1">
        <p>{t('budgetCard.this_month_spent_spent_reserved_reserved_remaining', {
          spent: formatMoney(usage.spent, usage.currency, undefined, t('common.unknown')),
          reserved: formatMoney(usage.reserved, usage.currency, undefined, t('common.unknown')),
          remaining: formatMoney(usage.remaining, usage.currency, undefined, t('quota.no_limit')),
        })}</p>
        {usage.amount !== null && <div className="flex h-2 overflow-hidden rounded bg-[var(--brand-card-border)]"
          role="meter" aria-label={t('budgetCard.monthly_budget_used')} aria-valuemin={0} aria-valuemax={usage.amount}
          aria-valuenow={Math.min(usage.amount, usage.spent + usage.reserved)}>
          <span className="shrink-0 bg-[var(--brand-primary)]" style={{ width: `${Math.min(100, 100 * usage.spent / usage.amount)}%` }} />
          <span className="bg-[var(--brand-primary)] opacity-50 shrink-0" style={{ width: `${Math.min(100, 100 * usage.reserved / usage.amount)}%` }} />
        </div>}
        {usage.unpriced_jobs > 0 && <p>{t('budgetCard.count_print_has_no_cost_and_is', { count: usage.unpriced_jobs })}</p>}
      </div>
      {editable && <Button type="submit" disabled={saving}>{t('budgetCard.save_budget')}</Button>}
    </form>}
    {feedback && <p role="status">{feedback}</p>}
  </>
}

export default function BudgetCard({ groupId }: { groupId: number | null }) {
  const { t } = useTranslation()
  const [selectedOrg, setSelectedOrg] = useState<number | null>(null)
  const orgId = groupId ?? selectedOrg
  const [choices, setChoices] = useState<{ id: number; name: string }[]>([])
  const [error, setError] = useState('')
  useEffect(() => {
    if (groupId === null) orgs.list().then(setChoices).catch(e => setError(e.message))
  }, [groupId])
  return <section aria-label={t('budgetCard.budget')} className="mb-6 space-y-3 rounded border border-[var(--brand-card-border)] p-4">
    <h3 className="text-lg font-semibold">{t('budgetCard.budget')}</h3>
    {groupId === null && <Select label={t('budgetCard.budget_for')} value={orgId ?? ''} onChange={e => setSelectedOrg(e.target.value ? Number(e.target.value) : null)}>
      <option value="">{t('budgetCard.prints_without_an_organisation')}</option>
      {choices.map(org => <option key={org.id} value={org.id}>{org.name}</option>)}
    </Select>}
    {error && <p role="alert">{error}</p>}
    <BudgetEditor key={orgId ?? 'unscoped'} orgId={orgId} ownScope={orgId === groupId} />
  </section>
}
