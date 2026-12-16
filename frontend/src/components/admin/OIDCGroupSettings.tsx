import { useRef } from 'react'
import type { OIDCGroupMapping, OIDCGroupRule } from '../../api'
import type { Organization } from '../../types'
import { Button, Card, Input, Select, Switch } from '../ui'

interface Props {
  mapping: OIDCGroupMapping
  onChange: (next: OIDCGroupMapping) => void
  organizations: Pick<Organization, 'id' | 'name'>[] | null
  organizationsReady: boolean
}

export default function OIDCGroupSettings({ mapping, onChange, organizations, organizationsReady }: Props) {
  const { rules } = mapping
  const fields = useRef<(HTMLInputElement | null)[]>([])
  const add = useRef<HTMLButtonElement>(null)
  const update = (index: number, change: Partial<OIDCGroupRule>) => {
    onChange({ ...mapping, rules: rules.map((rule, i) => i === index ? { ...rule, ...change } : rule) })
  }
  const replace = (next: OIDCGroupRule[], focus: number) => {
    // Without a rule nobody could be listed, so the restriction goes with the last one.
    onChange({ ...mapping, rules: next, only_listed: mapping.only_listed && next.length > 0 })
    requestAnimationFrame(() => (fields.current[focus] ?? add.current)?.focus())
  }
  const move = (index: number, to: number) => {
    const next = [...rules]
    next.splice(to, 0, ...next.splice(index, 1))
    replace(next, to)
  }

  return (
    <Card className="min-w-0 space-y-4 border border-[var(--brand-card-border)]">
      <h4 className="font-semibold text-[var(--brand-text-primary)]">Groups</h4>
      <p className="text-sm text-[var(--brand-text-secondary)]">
        The first matching rule wins. Group values are case-sensitive. For Microsoft Entra, turn on the groups claim and enter group IDs instead of names.
      </p>
      <Input label="Group claim name" value={mapping.claim} maxLength={512}
        onChange={event => onChange({ ...mapping, claim: event.target.value })} />
      {rules.map((rule, i) => {
        const missing = rule.group_id !== null && !organizations?.some(org => org.id === rule.group_id)
        return (
          <fieldset key={i} className="min-w-0 space-y-3 rounded-lg border border-[var(--brand-card-border)] p-3">
            <legend className="px-1 text-sm font-medium">Rule {i + 1}</legend>
            <div className="grid min-w-0 gap-3 md:grid-cols-3">
              <Input label="Group value" ref={node => { fields.current[i] = node }} maxLength={512}
                value={rule.value} onChange={event => update(i, { value: event.target.value })} />
              {(organizations || missing) && (
                <Select label="Organization" wrapperClassName="min-w-0" value={rule.group_id ?? ''}
                  onChange={event => update(i, { group_id: event.target.value ? Number(event.target.value) : null })}>
                  <option value="">Any organization</option>
                  {missing && <option value={rule.group_id!} disabled>Organization #{rule.group_id}</option>}
                  {organizations?.map(org => <option key={org.id} value={org.id}>{org.name}</option>)}
                </Select>
              )}
              <Select label="Role" value={rule.role} onChange={event => update(i, { role: event.target.value as OIDCGroupRule['role'] })}
                options={[{ value: 'viewer', label: 'Viewer' }, { value: 'operator', label: 'Operator' }]} />
            </div>
            {missing && organizationsReady && <p role="alert" className="text-sm text-[var(--status-failed)]">
              This organization is no longer available. ODIN skips this rule until you change the organization.
            </p>}
            <div className="flex flex-wrap gap-2">
              <Button variant="secondary" className="min-h-11" aria-label={`Move rule ${i + 1} up`}
                disabled={i === 0} onClick={() => move(i, i - 1)}>Move up</Button>
              <Button variant="secondary" className="min-h-11" aria-label={`Move rule ${i + 1} down`}
                disabled={i === rules.length - 1} onClick={() => move(i, i + 1)}>Move down</Button>
              <Button variant="ghost" className="min-h-11" aria-label={`Remove rule ${i + 1}`}
                onClick={() => replace(rules.filter((_, index) => index !== i), i)}>Remove</Button>
            </div>
          </fieldset>
        )
      })}
      <Button ref={add} variant="secondary" className="min-h-11" disabled={rules.length >= 100}
        onClick={() => replace([...rules, { value: '', group_id: null, role: 'viewer' }], rules.length)}>Add rule</Button>
      <p className="text-sm text-[var(--brand-text-secondary)]">
        {organizations && 'The first match sets the organization for new users. “Any organization” uses the default. Existing users stay in their organization and follow the first rule that applies there. '}
        Add at least one rule to use these options. Administrators are exempt.
      </p>
      <Switch label="Only people in a listed group can sign in" checked={mapping.only_listed} disabled={!rules.length && !mapping.only_listed}
        onChange={event => onChange({ ...mapping, only_listed: event.target.checked })} />
      <Switch label="Update roles at every sign-in" checked={mapping.update_roles}
        description="If we can check the groups and none match, eligible users become viewers. Accounts with a local password, two-step verification or school roster access keep their roles."
        onChange={event => onChange({ ...mapping, update_roles: event.target.checked })} />
    </Card>
  )
}
