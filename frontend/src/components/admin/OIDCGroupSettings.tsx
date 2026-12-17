import { useTranslation } from '../../contexts/I18nContext'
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
  const { t } = useTranslation()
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
      <h4 className="font-semibold text-[var(--brand-text-primary)]">{t('oidcGroup.groups')}</h4>
      <p className="text-sm text-[var(--brand-text-secondary)]">
        {t('oidcGroup.the_first_matching_rule_wins_group_values')}
      </p>
      <Input label={t('oidcGroup.group_claim_name')} value={mapping.claim} maxLength={512}
        onChange={event => onChange({ ...mapping, claim: event.target.value })} />
      {rules.map((rule, i) => {
        const missing = rule.group_id !== null && !organizations?.some(org => org.id === rule.group_id)
        return (
          <fieldset key={i} className="min-w-0 space-y-3 rounded-lg border border-[var(--brand-card-border)] p-3">
            <legend className="px-1 text-sm font-medium">{t('oidcGroup.rule_number', { number: i + 1 })}</legend>
            <div className="grid min-w-0 gap-3 md:grid-cols-3">
              <Input label={t('oidcGroup.group_value')} ref={node => { fields.current[i] = node }} maxLength={512}
                value={rule.value} onChange={event => update(i, { value: event.target.value })} />
              {(organizations || missing) && (
                <Select label={t('nav.org')} wrapperClassName="min-w-0" value={rule.group_id ?? ''}
                  onChange={event => update(i, { group_id: event.target.value ? Number(event.target.value) : null })}>
                  <option value="">{t('oidcGroup.any_organization')}</option>
                  {missing && <option value={rule.group_id!} disabled>{t('oidcGroup.organization_id', { id: rule.group_id! })}</option>}
                  {organizations?.map(org => <option key={org.id} value={org.id}>{org.name}</option>)}
                </Select>
              )}
              <Select label={t('oidcGroup.role')} value={rule.role} onChange={event => update(i, { role: event.target.value as OIDCGroupRule['role'] })}
                options={[{ value: 'viewer', label: t('permissions.viewer') }, { value: 'operator', label: t('permissions.operator') }]} />
            </div>
            {missing && organizationsReady && <p role="alert" className="text-sm text-[var(--status-failed)]">
              {t('oidcGroup.this_organization_is_no_longer_available_odin')}
            </p>}
            <div className="flex flex-wrap gap-2">
              <Button variant="secondary" className="min-h-11" aria-label={t('oidcGroup.move_rule_value_up', { value: i + 1 })}
                disabled={i === 0} onClick={() => move(i, i - 1)}>{t('oidcGroup.move_up')}</Button>
              <Button variant="secondary" className="min-h-11" aria-label={t('oidcGroup.move_rule_value_down', { value: i + 1 })}
                disabled={i === rules.length - 1} onClick={() => move(i, i + 1)}>{t('oidcGroup.move_down')}</Button>
              <Button variant="ghost" className="min-h-11" aria-label={t('oidcGroup.remove_rule_value', { value: i + 1 })}
                onClick={() => replace(rules.filter((_, index) => index !== i), i)}>{t('common.remove')}</Button>
            </div>
          </fieldset>
        )
      })}
      <Button ref={add} variant="secondary" className="min-h-11" disabled={rules.length >= 100}
        onClick={() => replace([...rules, { value: '', group_id: null, role: 'viewer' }], rules.length)}>{t('oidcGroup.add_rule')}</Button>
      <p className="text-sm text-[var(--brand-text-secondary)]">
        {organizations && t('oidcGroup.the_first_match_sets_the_organization_for')}
        {t('oidcGroup.add_at_least_one_rule_to_use')}
      </p>
      <Switch label={t('oidcGroup.only_people_in_a_listed_group_can')} checked={mapping.only_listed} disabled={!rules.length && !mapping.only_listed}
        onChange={event => onChange({ ...mapping, only_listed: event.target.checked })} />
      <Switch label={t('oidcGroup.update_roles_at_every_sign_in')} checked={mapping.update_roles}
        description={t('oidcGroup.if_we_can_check_the_groups_and')}
        onChange={event => onChange({ ...mapping, update_roles: event.target.checked })} />
    </Card>
  )
}
