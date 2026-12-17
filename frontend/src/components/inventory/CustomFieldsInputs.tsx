/// <reference lib="es2022.object" />
import { useTranslation } from '../../contexts/I18nContext'
import { english } from '../../i18n/translate'
import { useEffect, useRef, useState } from 'react'
import { useQuery } from '@tanstack/react-query'
import { customFields as customFieldsApi, type DefinitionScope } from '../../api/inventory'
import { useFarmConfig } from '../../hooks/useFarmConfig'
import type { CustomFieldDefinition, CustomFieldEntity, CustomFieldValue, CustomFieldValues } from '../../types/inventory'
import { farmInstant, farmWallMinute } from '../../utils/farmTime'

type InputValue = string | string[]
type DraftEntry = { original: CustomFieldValue | undefined; changed: boolean; input?: InputValue }
export type CustomFieldDraft = Record<string, DraftEntry>

function own<T>(values: Record<string, T> | undefined, key: string): T | undefined {
  return values && Object.hasOwn(values, key) ? values[key] : undefined
}

export function effectiveDefinitions(definitions: CustomFieldDefinition[], orgId?: number | null) {
  const overrides = new Set(definitions.filter(d => d.org_id != null && d.org_id === orgId).map(d => d.key))
  return definitions.filter(d => d.org_id == null ? !overrides.has(d.key) : d.org_id === orgId)
}

export function useCustomFieldDefinitions(entity: CustomFieldEntity, scope: DefinitionScope = {}) {
  return useQuery({
    queryKey: ['custom-fields', entity, scope],
    queryFn: () => customFieldsApi.list(entity, scope),
  })
}

function useFieldFarmTime(definitions: CustomFieldDefinition[]) {
  const { t } = useTranslation()
  const enabled = definitions.some(d => d.field_type === 'datetime')
  const config = useFarmConfig(enabled)
  const zone = config.data?.farm_timezone_effective?.zone
  const retry = enabled && !zone && config.isError ? () => { void config.refetch() } : undefined
  const label = zone ?? (retry ? '' : t('customField.loading'))
  return { zone, label, retry }
}

function FarmTimeError({ retry }: { retry?: () => void }) {
  const { t } = useTranslation()
  if (!retry) return null
  return <p role="alert">
    {t('customField.load_failed')}{' '}
    <button type="button" className="underline" onClick={retry}>{t('common.try_again')}</button>
  </p>
}

export function useCustomFieldDraft(definitions: CustomFieldDefinition[], values?: CustomFieldValues) {
  const [edits, setDraft] = useState<CustomFieldDraft>({})
  const farmTime = useFieldFarmTime(definitions)
  const draft: CustomFieldDraft = {}
  for (const def of definitions) {
    draft[def.key] = own(edits, def.key) ?? { original: own(values, def.key), changed: false }
  }
  return { draft, setDraft, farmTime }
}

function displayedInput(entry: DraftEntry | undefined, def: CustomFieldDefinition, zone?: string): InputValue {
  if (entry?.changed) return entry.input ?? ''
  const value = entry?.original
  if (value == null) return ''
  if (def.field_type === 'datetime') return zone ? farmWallMinute(new Date(String(value)), zone) : ''
  return Array.isArray(value) ? value.map(String) : String(value)
}

export function buildCustomFieldsPayload(
  definitions: CustomFieldDefinition[],
  draft: CustomFieldDraft,
  farmZone: string | undefined,
  isCreate: boolean,
  t = english,
): { payload: CustomFieldValues | undefined; error: string | null } {
  if (definitions.length === 0) return { payload: undefined, error: null }
  const out: CustomFieldValues = {}

  for (const def of definitions) {
    const entry = own(draft, def.key)
    if (!entry?.changed) continue
    const raw = entry.input

    if (def.field_type === 'text') {
      const text = typeof raw === 'string' ? raw.trim() : ''
      if (text === '') {
        if (!isCreate) out[def.key] = null
      } else {
        if (text.length > 500) return { payload: undefined, error: t('customField.max_chars', { field: def.label }) }
        out[def.key] = text
      }
      continue
    }

    if (def.field_type === 'integer') {
      const text = typeof raw === 'string' ? raw.trim() : ''
      if (text === '') {
        if (!isCreate) out[def.key] = null
      } else {
        const num = Number(text)
        if (!Number.isSafeInteger(num)) return { payload: undefined, error: t('customField.integer', { field: def.label }) }
        out[def.key] = num
      }
      continue
    }

    if (def.field_type === 'float') {
      const text = typeof raw === 'string' ? raw.trim() : ''
      if (text === '') {
        if (!isCreate) out[def.key] = null
      } else {
        const num = Number(text)
        if (!Number.isFinite(num)) return { payload: undefined, error: t('customField.number', { field: def.label }) }
        out[def.key] = num
      }
      continue
    }

    if (def.field_type === 'integer_range' || def.field_type === 'float_range') {
      const [lowRaw, highRaw] = Array.isArray(raw) && raw.length === 2 ? raw : ['', '']
      const lowText = String(lowRaw ?? '').trim()
      const highText = String(highRaw ?? '').trim()
      if (lowText === '' && highText === '') {
        if (!isCreate) out[def.key] = null
      } else if (lowText === '' || highText === '') {
        return { payload: undefined, error: t('customField.range', { field: def.label }) }
      } else {
        const low = Number(lowText)
        const high = Number(highText)
        if (def.field_type === 'integer_range') {
          if (!Number.isSafeInteger(low) || !Number.isSafeInteger(high)) {
            return { payload: undefined, error: t('customField.integers', { field: def.label }) }
          }
        } else if (!Number.isFinite(low) || !Number.isFinite(high)) {
          return { payload: undefined, error: t('customField.numbers', { field: def.label }) }
        }
        if (low > high) return { payload: undefined, error: t('customField.order', { field: def.label }) }
        out[def.key] = [low, high]
      }
      continue
    }

    if (def.field_type === 'datetime') {
      const text = typeof raw === 'string' ? raw.trim() : ''
      if (text === '') {
        if (!isCreate) out[def.key] = null
      } else {
        try {
          if (!farmZone) return { payload: undefined, error: t('customField.loading') }
          out[def.key] = farmInstant(text, farmZone, t)
        } catch (err) {
          return { payload: undefined, error: `${def.label}: ${(err as Error).message}` }
        }
      }
      continue
    }

    if (def.field_type === 'boolean') {
      if (raw === 'true') out[def.key] = true
      else if (raw === 'false') out[def.key] = false
      else if (!isCreate) out[def.key] = null
      continue
    }

    if (def.field_type === 'choice') {
      if (def.multi_choice) {
        const list = Array.isArray(raw) ? raw : []
        if (list.length === 0) {
          if (!isCreate) out[def.key] = null
        } else {
          out[def.key] = list
        }
      } else {
        const text = typeof raw === 'string' ? raw : ''
        if (text === '') {
          if (!isCreate) out[def.key] = null
        } else {
          out[def.key] = text
        }
      }
    }
  }

  return { payload: Object.keys(out).length > 0 ? out : undefined, error: null }
}

interface CustomFieldsFormGroupProps {
  definitions: CustomFieldDefinition[]
  draft: CustomFieldDraft
  onChange: (next: CustomFieldDraft) => void
  farmTime: ReturnType<typeof useFieldFarmTime>
  idPrefix: string
}

export function CustomFieldsFormGroup({
  definitions,
  draft,
  onChange,
  farmTime,
  idPrefix,
}: CustomFieldsFormGroupProps) {
  const { t } = useTranslation()
  if (definitions.length === 0) return null

  const inputClass =
    'w-full min-w-0 min-h-11 sm:min-h-0 bg-[var(--brand-input-bg)] border border-[var(--brand-card-border)] rounded-md px-3 py-2 text-sm text-[var(--brand-text-primary)]'

  const setKey = (key: string, value: string | [string, string] | string[]) => {
    onChange({ ...draft, [key]: { original: own(draft, key)?.original, changed: true, input: value } })
  }

  return (
    <fieldset className="space-y-3 border-t border-[var(--brand-card-border)] pt-3 min-w-0">
      <legend className="text-sm font-medium text-[var(--brand-text-secondary)]">{t('customField.more')}</legend>
      <FarmTimeError retry={farmTime.retry} />
      {definitions.map(def => {
        const fieldId = `${idPrefix}-cf-${def.key}`
        const val = displayedInput(own(draft, def.key), def, farmTime.zone)

        if (def.field_type === 'text') {
          return (
            <div key={def.key} className="min-w-0">
              <label htmlFor={fieldId} className="block text-sm text-[var(--brand-text-muted)] mb-1">
                {def.label}
              </label>
              <textarea
                id={fieldId}
                rows={2}
                maxLength={500}
                value={typeof val === 'string' ? val : ''}
                onChange={e => setKey(def.key, e.target.value)}
                className={inputClass}
              />
            </div>
          )
        }

        if (def.field_type === 'integer' || def.field_type === 'float') {
          return (
            <div key={def.key} className="min-w-0">
              <label htmlFor={fieldId} className="block text-sm text-[var(--brand-text-muted)] mb-1">
                {def.label}
              </label>
              <input
                id={fieldId}
                type="number"
                step={def.field_type === 'integer' ? '1' : 'any'}
                value={typeof val === 'string' ? val : ''}
                onChange={e => setKey(def.key, e.target.value)}
                className={inputClass}
              />
            </div>
          )
        }

        if (def.field_type === 'integer_range' || def.field_type === 'float_range') {
          const [low, high] = Array.isArray(val) && val.length === 2 ? val : ['', '']
          const step = def.field_type === 'integer_range' ? '1' : 'any'
          return (
            <fieldset key={def.key} className="min-w-0">
              <legend className="block text-sm text-[var(--brand-text-muted)] mb-1">{def.label}</legend>
              <div className="grid grid-cols-1 sm:grid-cols-2 gap-2">
                <div className="min-w-0">
                  <label htmlFor={`${fieldId}-min`} className="block text-xs text-[var(--brand-text-muted)] mb-1">
                    {t('customField.min', { field: def.label })}
                  </label>
                  <input
                    id={`${fieldId}-min`}
                    type="number"
                    step={step}
                    value={low}
                    onChange={e => setKey(def.key, [e.target.value, high])}
                    className={inputClass}
                  />
                </div>
                <div className="min-w-0">
                  <label htmlFor={`${fieldId}-max`} className="block text-xs text-[var(--brand-text-muted)] mb-1">
                    {t('customField.max', { field: def.label })}
                  </label>
                  <input
                    id={`${fieldId}-max`}
                    type="number"
                    step={step}
                    value={high}
                    onChange={e => setKey(def.key, [low, e.target.value])}
                    className={inputClass}
                  />
                </div>
              </div>
            </fieldset>
          )
        }

        if (def.field_type === 'datetime') {
          return (
            <div key={def.key} className="min-w-0">
              <label htmlFor={fieldId} className="block text-sm text-[var(--brand-text-muted)] mb-1">
                {def.label}{farmTime.label && ` (${farmTime.label})`}
              </label>
              <input
                id={fieldId}
                disabled={!farmTime.zone}
                type="datetime-local"
                value={typeof val === 'string' ? val : ''}
                onChange={e => setKey(def.key, e.target.value)}
                className={inputClass}
              />
            </div>
          )
        }

        if (def.field_type === 'boolean') {
          return (
            <div key={def.key} className="min-w-0">
              <label htmlFor={fieldId} className="block text-sm text-[var(--brand-text-muted)] mb-1">
                {def.label}
              </label>
              <select
                id={fieldId}
                value={typeof val === 'string' ? val : ''}
                onChange={e => setKey(def.key, e.target.value)}
                className={inputClass}
              >
                <option value="">{t('spools.unset')}</option>
                <option value="true">{t('common.yes')}</option>
                <option value="false">{t('common.no')}</option>
              </select>
            </div>
          )
        }

        if (def.field_type === 'choice' && def.multi_choice) {
          const selected = Array.isArray(val) ? val : []
          const options = [...(def.choices || [])]
          for (const s of selected) {
            if (!options.includes(s)) options.push(s)
          }
          return (
            <fieldset key={def.key} className="space-y-1.5 min-w-0">
              <legend className="text-sm text-[var(--brand-text-muted)] mb-1">{def.label}</legend>
              <div className="flex flex-wrap gap-3">
                {options.map(choice => {
                  const checked = selected.includes(choice)
                  return (
                    <label
                      key={choice}
                      className="flex items-center gap-2 text-sm text-[var(--brand-text-secondary)] min-h-11 sm:min-h-0"
                    >
                      <input
                        type="checkbox"
                        checked={checked}
                        onChange={e => {
                          const next = e.target.checked
                            ? [...selected, choice]
                            : selected.filter(item => item !== choice)
                          setKey(def.key, next)
                        }}
                      />
                      <span className="break-words">{choice}</span>
                    </label>
                  )
                })}
              </div>
            </fieldset>
          )
        }

        if (def.field_type === 'choice') {
          const current = typeof val === 'string' ? val : ''
          const options = [...(def.choices || [])]
          if (current && !options.includes(current)) options.push(current)
          return (
            <div key={def.key} className="min-w-0">
              <label htmlFor={fieldId} className="block text-sm text-[var(--brand-text-muted)] mb-1">
                {def.label}
              </label>
              <select
                id={fieldId}
                value={current}
                onChange={e => setKey(def.key, e.target.value)}
                className={inputClass}
              >
                <option value="">{t('spools.unset')}</option>
                {options.map(choice => (
                  <option key={choice} value={choice}>{choice}</option>
                ))}
              </select>
            </div>
          )
        }

        return null
      })}
    </fieldset>
  )
}

export function formatCustomFieldDisplayValue(
  value: CustomFieldValue,
  def: CustomFieldDefinition | undefined,
  farmZone: string,
  t = english,
): string {
  if (value === null || value === undefined) return ''
  if (def?.field_type === 'boolean' || typeof value === 'boolean') {
    return value ? t('common.yes') : t('common.no')
  }
  if (Array.isArray(value)) {
    if (def?.field_type === 'integer_range' || def?.field_type === 'float_range') {
      return `${value[0]} – ${value[1]}`
    }
    return t.locale === 'en' ? value.join(', ') : new Intl.ListFormat(t.locale).format(value.map(String))
  }
  if (def?.field_type === 'datetime' && typeof value === 'string') {
    const dt = new Date(value)
    if (Number.isFinite(dt.getTime())) {
      try {
        return new Intl.DateTimeFormat(t.locale === 'en' ? undefined : t.locale, {
          timeZone: farmZone,
          dateStyle: 'medium',
          timeStyle: 'short',
        }).format(dt)
      } catch {
        return value
      }
    }
  }
  return String(value)
}

function FarmDateValue({ value, def }: { value: CustomFieldValue; def: CustomFieldDefinition }) {
  const { t } = useTranslation()
  const zone = useFarmConfig(true).data?.farm_timezone_effective?.zone
  return zone ? formatCustomFieldDisplayValue(value, def, zone, t) : String(value)
}

export function CustomFieldsDisplay({
  values,
  definitions,
}: {
  values?: CustomFieldValues
  definitions?: CustomFieldDefinition[]
}) {
  const { t } = useTranslation()
  if (!values) return null
  const entries = (definitions
    ? definitions.map(def => ({ key: def.key, label: def.label, value: own(values, def.key), def }))
    : Object.entries(values).map(([key, value]) => ({ key, label: key, value, def: undefined }))
  ).filter(({ value }) => value != null && value !== '' && !(Array.isArray(value) && value.length === 0))

  if (entries.length === 0) return null

  return (
    <dl className="text-xs text-[var(--brand-text-muted)] mb-3 space-y-1 min-w-0">
      {entries.map(entry => (
        <div key={entry.key} className="flex flex-wrap gap-x-1.5 min-w-0">
          <dt className="min-w-0 break-words font-medium text-[var(--brand-text-secondary)]">{entry.label}:</dt>
          <dd className="break-words min-w-0">{entry.def?.field_type === 'datetime'
            ? <FarmDateValue value={entry.value} def={entry.def} />
            : formatCustomFieldDisplayValue(entry.value, entry.def, '', t)}</dd>
        </div>
      ))}
    </dl>
  )
}

type FilterInput = string | { start: string; end: string }
type FilterEntry = { input: FilterInput; applied?: string; invalid?: boolean }
type FilterEntries = Record<number, FilterEntry>

function spoolFilterDefinitions(visible: CustomFieldDefinition[]): CustomFieldDefinition[] {
  const byKey = new Map<string, CustomFieldDefinition[]>()
  for (const def of visible) {
    const group = byKey.get(def.key)
    if (group) group.push(def)
    else byKey.set(def.key, [def])
  }
  return Array.from(byKey.values(), group => {
    const first = group[0]
    if (group.length === 1) return first
    const type = group.every(d => d.field_type === first.field_type) ? first.field_type : 'text'
    return {
      ...first,
      label: [...new Set(group.map(d => d.label))].join(' / '),
      field_type: type,
      choices: type === 'choice' ? [...new Set(group.flatMap(d => d.choices ?? []))] : null,
    }
  })
}

export function useSpoolCustomFilters(visible: CustomFieldDefinition[], orgId?: number | null) {
  const definitions = spoolFilterDefinitions(visible)
  const scope = String(orgId ?? 'all')
  const [byScope, setByScope] = useState<Record<string, FilterEntries>>({})
  const entries = byScope[scope] ?? {}
  const timers = useRef(new Map<string, ReturnType<typeof setTimeout>>())
  useEffect(() => () => timers.current.forEach(clearTimeout), [])
  const farmTime = useFieldFarmTime(definitions)

  function setEntry(id: number, patch: Partial<FilterEntry>) {
    setByScope(prev => {
      const current = prev[scope] ?? {}
      return { ...prev, [scope]: { ...current, [id]: { ...current[id], ...patch } } }
    })
  }

  function update(def: CustomFieldDefinition, input: FilterInput) {
    if (typeof input !== 'string') {
      if (!farmTime.zone) return
      try {
        const start = input.start && farmInstant(input.start, farmTime.zone)
        const end = input.end && farmInstant(input.end, farmTime.zone)
        setEntry(def.id, { input, applied: start || end ? `${start}|${end}` : '', invalid: false })
      } catch {
        setEntry(def.id, { input, invalid: true })
      }
    } else if (def.field_type === 'text') {
      setEntry(def.id, { input })
      const timerKey = `${scope}:${def.id}`
      clearTimeout(timers.current.get(timerKey))
      timers.current.set(timerKey, setTimeout(() => {
        timers.current.delete(timerKey)
        setEntry(def.id, { applied: input.trim() })
      }, 250))
    } else {
      setEntry(def.id, { input, applied: input.trim() })
    }
  }

  function clear() {
    for (const [key, timer] of timers.current) {
      if (key.startsWith(scope + ':')) {
        clearTimeout(timer)
        timers.current.delete(key)
      }
    }
    setByScope(prev => ({ ...prev, [scope]: {} }))
  }

  const custom: Record<string, string> = {}
  for (const def of definitions) {
    const value = entries[def.id]?.applied
    if (value) custom[def.key] = value
  }
  return { custom, controls: { definitions, entries, farmTime, update, clear } }
}

export function SpoolCustomFieldFilters({ definitions, entries, farmTime, update, clear }:
  ReturnType<typeof useSpoolCustomFilters>['controls']) {
  const { t } = useTranslation()
  if (definitions.length === 0) return null

  const inputClass =
    'w-full min-w-0 min-h-11 sm:min-h-0 bg-[var(--brand-input-bg)] border border-[var(--brand-card-border)] rounded-md px-2.5 py-1.5 text-xs md:text-sm text-[var(--brand-text-primary)]'

  const hasActive = definitions.some(def => {
    const input = entries[def.id]?.input
    return typeof input === 'string' ? input !== '' : Boolean(input?.start || input?.end)
  })

  return (
    <div className="mb-4 p-3 rounded-md border border-[var(--brand-card-border)] bg-[var(--brand-card-bg)] space-y-2 min-w-0">
      <div className="flex items-center justify-between gap-2">
        <span className="text-xs font-medium text-[var(--brand-text-secondary)]">{t('customField.filter')}</span>
        {hasActive && (
          <button
            type="button"
            onClick={clear}
            className="text-xs underline text-[var(--brand-primary)] min-h-11 sm:min-h-0 px-1"
          >
            {t('customField.clear')}
          </button>
        )}
      </div>
      <FarmTimeError retry={farmTime.retry} />
      <div className="grid grid-cols-1 sm:grid-cols-2 lg:grid-cols-3 gap-3 min-w-0">
        {definitions.map(def => {
          const id = `spool-filter-cf-${def.id}`
          const current = entries[def.id]?.input

          if (def.field_type === 'boolean') {
            return (
              <div key={def.id} className="min-w-0">
                <label htmlFor={id} className="block text-xs text-[var(--brand-text-muted)] mb-1">
                  {def.label}
                </label>
                <select
                  id={id}
                  value={typeof current === 'string' ? current : ''}
                  onChange={e => update(def, e.target.value)}
                  className={inputClass}
                >
                  <option value="">{t('customField.any')}</option>
                  <option value="true">{t('common.yes')}</option>
                  <option value="false">{t('common.no')}</option>
                </select>
              </div>
            )
          }

          if (def.field_type === 'choice') {
            return (
              <div key={def.id} className="min-w-0">
                <label htmlFor={id} className="block text-xs text-[var(--brand-text-muted)] mb-1">
                  {def.label}
                </label>
                <select
                  id={id}
                  value={typeof current === 'string' ? current : ''}
                  onChange={e => update(def, e.target.value)}
                  className={inputClass}
                >
                  <option value="">{t('customField.any')}</option>
                  {(def.choices || []).map(choice => (
                    <option key={choice} value={choice}>{choice}</option>
                  ))}
                </select>
              </div>
            )
          }

          if (def.field_type === 'datetime') {
            const pair = typeof current === 'object' && current ? current : { start: '', end: '' }
            return (
              <fieldset key={def.id} className="min-w-0 sm:col-span-2 lg:col-span-1">
                <legend className="text-xs text-[var(--brand-text-muted)] mb-1">
                  {def.label}{farmTime.label && ` (${farmTime.label})`}
                </legend>
                <div className="grid grid-cols-1 sm:grid-cols-2 gap-2">
                  <input
                    disabled={!farmTime.zone}
                    type="datetime-local"
                    aria-label={t('customField.from', { field: def.label })}
                    value={pair.start}
                    onChange={e => update(def, { ...pair, start: e.target.value })}
                    className={inputClass}
                  />
                  <input
                    disabled={!farmTime.zone}
                    type="datetime-local"
                    aria-label={t('customField.to', { field: def.label })}
                    value={pair.end}
                    onChange={e => update(def, { ...pair, end: e.target.value })}
                    className={inputClass}
                  />
                </div>
                {entries[def.id]?.invalid && <p role="alert">{t('customField.gap')}</p>}
              </fieldset>
            )
          }

          const isNumber =
            def.field_type === 'integer' ||
            def.field_type === 'float' ||
            def.field_type === 'integer_range' ||
            def.field_type === 'float_range'
          return (
            <div key={def.id} className="min-w-0">
              <label htmlFor={id} className="block text-xs text-[var(--brand-text-muted)] mb-1">
                {def.label}
              </label>
              <input
                id={id}
                type={isNumber ? 'number' : 'text'}
                step={def.field_type === 'integer' ? '1' : isNumber ? 'any' : undefined}
                value={typeof current === 'string' ? current : ''}
                onChange={e => update(def, e.target.value)}
                placeholder={isNumber ? t('customField.value') : t('customField.contains')}
                className={inputClass}
              />
            </div>
          )
        })}
      </div>
    </div>
  )
}
