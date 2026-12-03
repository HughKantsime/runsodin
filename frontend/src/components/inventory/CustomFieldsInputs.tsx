import { useContext } from 'react'
import { QueryClient, QueryClientContext, useQuery } from '@tanstack/react-query'
import { config as configApi } from '../../api'
import { customFields as customFieldsApi } from '../../api/inventory'
import type { CustomFieldDefinition, CustomFieldEntity, CustomFieldValue, CustomFieldValues } from '../../types/inventory'
import { browserTimeZone, farmInstant, farmWallMinute } from '../../utils/farmTime'

export type CustomFieldDraft = Record<string, string | [string, string] | string[]>

const _fallbackQueryClient = new QueryClient({ defaultOptions: { queries: { enabled: false, retry: false } } })

export function useFarmTimeZone(): string {
  const ctx = useContext(QueryClientContext)
  const canFetch = Boolean(ctx && typeof configApi?.get === 'function')
  const { data } = useQuery(
    {
      queryKey: ['config'],
      queryFn: () => configApi.get(),
      staleTime: 60_000,
      enabled: canFetch,
    },
    ctx ?? _fallbackQueryClient,
  )
  return data?.farm_timezone_effective?.zone || browserTimeZone()
}

export function useCustomFieldDefinitions(entity: CustomFieldEntity, orgId?: number | null) {
  const ctx = useContext(QueryClientContext)
  const canFetch = Boolean(ctx && typeof customFieldsApi?.list === 'function')
  return useQuery(
    {
      queryKey: ['custom-fields', entity, orgId ?? null],
      queryFn: () => customFieldsApi.list(entity, orgId),
      enabled: canFetch,
    },
    ctx ?? _fallbackQueryClient,
  )
}

export function initialDraftForFields(
  definitions: CustomFieldDefinition[],
  values: CustomFieldValues | undefined,
  farmZone: string,
): CustomFieldDraft {
  const draft: CustomFieldDraft = {}
  const raw = values || {}
  for (const def of definitions) {
    const val = raw[def.key]
    if (def.field_type === 'integer_range' || def.field_type === 'float_range') {
      if (Array.isArray(val) && val.length === 2) {
        draft[def.key] = [String(val[0]), String(val[1])]
      } else {
        draft[def.key] = ['', '']
      }
    } else if (def.field_type === 'choice' && def.multi_choice) {
      draft[def.key] = Array.isArray(val) ? val.map(String) : []
    } else if (def.field_type === 'boolean') {
      draft[def.key] = val === true ? 'true' : val === false ? 'false' : ''
    } else if (def.field_type === 'datetime') {
      if (typeof val === 'string' && val) {
        const dt = new Date(val)
        draft[def.key] = Number.isFinite(dt.getTime()) ? farmWallMinute(dt, farmZone) : ''
      } else {
        draft[def.key] = ''
      }
    } else {
      draft[def.key] = val != null ? String(val) : ''
    }
  }
  return draft
}

export function buildCustomFieldsPayload(
  definitions: CustomFieldDefinition[],
  draft: CustomFieldDraft,
  initialValues: CustomFieldValues | undefined,
  farmZone: string,
  isCreate: boolean,
): { payload: CustomFieldValues | undefined; error: string | null } {
  if (definitions.length === 0) return { payload: undefined, error: null }
  const existing = initialValues || {}
  const out: CustomFieldValues = {}

  for (const def of definitions) {
    const raw = draft[def.key]
    const hadValue = existing[def.key] !== undefined && existing[def.key] !== null

    if (def.field_type === 'text') {
      const text = typeof raw === 'string' ? raw.trim() : ''
      if (text === '') {
        if (!isCreate && hadValue) out[def.key] = null
      } else {
        if (text.length > 500) return { payload: undefined, error: `${def.label} must be at most 500 characters.` }
        out[def.key] = text
      }
      continue
    }

    if (def.field_type === 'integer') {
      const text = typeof raw === 'string' ? raw.trim() : ''
      if (text === '') {
        if (!isCreate && hadValue) out[def.key] = null
      } else {
        const num = Number(text)
        if (!Number.isSafeInteger(num)) return { payload: undefined, error: `${def.label} must be a whole number.` }
        out[def.key] = num
      }
      continue
    }

    if (def.field_type === 'float') {
      const text = typeof raw === 'string' ? raw.trim() : ''
      if (text === '') {
        if (!isCreate && hadValue) out[def.key] = null
      } else {
        const num = Number(text)
        if (!Number.isFinite(num)) return { payload: undefined, error: `${def.label} must be a number.` }
        out[def.key] = num
      }
      continue
    }

    if (def.field_type === 'integer_range' || def.field_type === 'float_range') {
      const [lowRaw, highRaw] = Array.isArray(raw) && raw.length === 2 ? raw : ['', '']
      const lowText = String(lowRaw ?? '').trim()
      const highText = String(highRaw ?? '').trim()
      if (lowText === '' && highText === '') {
        if (!isCreate && hadValue) out[def.key] = null
      } else if (lowText === '' || highText === '') {
        return { payload: undefined, error: `${def.label} requires both a minimum and maximum value.` }
      } else {
        const low = Number(lowText)
        const high = Number(highText)
        if (def.field_type === 'integer_range') {
          if (!Number.isSafeInteger(low) || !Number.isSafeInteger(high)) {
            return { payload: undefined, error: `${def.label} values must be whole numbers.` }
          }
        } else if (!Number.isFinite(low) || !Number.isFinite(high)) {
          return { payload: undefined, error: `${def.label} values must be numbers.` }
        }
        if (low > high) return { payload: undefined, error: `${def.label} minimum cannot exceed maximum.` }
        out[def.key] = [low, high]
      }
      continue
    }

    if (def.field_type === 'datetime') {
      const text = typeof raw === 'string' ? raw.trim() : ''
      if (text === '') {
        if (!isCreate && hadValue) out[def.key] = null
      } else {
        try {
          out[def.key] = farmInstant(text, farmZone)
        } catch (err) {
          return { payload: undefined, error: `${def.label}: ${(err as Error).message}` }
        }
      }
      continue
    }

    if (def.field_type === 'boolean') {
      if (raw === 'true') out[def.key] = true
      else if (raw === 'false') out[def.key] = false
      else if (!isCreate && hadValue) out[def.key] = null
      continue
    }

    if (def.field_type === 'choice') {
      if (def.multi_choice) {
        const list = Array.isArray(raw) ? raw : []
        if (list.length === 0) {
          if (!isCreate && hadValue) out[def.key] = null
        } else {
          out[def.key] = list
        }
      } else {
        const text = typeof raw === 'string' ? raw : ''
        if (text === '') {
          if (!isCreate && hadValue) out[def.key] = null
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
  farmZone: string
  idPrefix: string
}

export function CustomFieldsFormGroup({
  definitions,
  draft,
  onChange,
  farmZone,
  idPrefix,
}: CustomFieldsFormGroupProps) {
  if (definitions.length === 0) return null

  const inputClass =
    'w-full min-w-0 min-h-11 sm:min-h-0 bg-[var(--brand-input-bg)] border border-[var(--brand-card-border)] rounded-md px-3 py-2 text-sm text-[var(--brand-text-primary)]'

  const setKey = (key: string, value: string | [string, string] | string[]) => {
    onChange({ ...draft, [key]: value })
  }

  return (
    <fieldset className="space-y-3 border-t border-[var(--brand-card-border)] pt-3 min-w-0">
      <legend className="text-sm font-medium text-[var(--brand-text-secondary)]">More details</legend>
      {definitions.map(def => {
        const fieldId = `${idPrefix}-cf-${def.key}`
        const val = draft[def.key]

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
                    {def.label} minimum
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
                    {def.label} maximum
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
                {def.label} ({farmZone})
              </label>
              <input
                id={fieldId}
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
                <option value="">Not set</option>
                <option value="true">Yes</option>
                <option value="false">No</option>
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
                <option value="">Not set</option>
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
): string {
  if (value === null || value === undefined) return ''
  if (def?.field_type === 'boolean' || typeof value === 'boolean') {
    return value ? 'Yes' : 'No'
  }
  if (Array.isArray(value)) {
    if (def?.field_type === 'integer_range' || def?.field_type === 'float_range') {
      return `${value[0]} – ${value[1]}`
    }
    return value.join(', ')
  }
  if (def?.field_type === 'datetime' && typeof value === 'string') {
    const dt = new Date(value)
    if (Number.isFinite(dt.getTime())) {
      try {
        return new Intl.DateTimeFormat(undefined, {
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

export function CustomFieldsDisplay({
  values,
  definitions,
}: {
  values?: CustomFieldValues
  definitions?: CustomFieldDefinition[]
}) {
  const farmZone = useFarmTimeZone()
  if (!values) return null
  const byKey = new Map((definitions || []).map(d => [d.key, d]))
  const entries = (definitions && definitions.length > 0
    ? definitions.filter(d => values[d.key] !== undefined && values[d.key] !== null && values[d.key] !== '')
        .map(d => ({ key: d.key, label: d.label, value: values[d.key], def: d }))
    : Object.entries(values)
        .filter(([, v]) => v !== undefined && v !== null && v !== '')
        .map(([k, v]) => ({ key: k, label: byKey.get(k)?.label || k, value: v, def: byKey.get(k) }))
  ).filter(entry => !(Array.isArray(entry.value) && entry.value.length === 0))

  if (entries.length === 0) return null

  return (
    <dl className="text-xs text-[var(--brand-text-muted)] mb-3 space-y-1 min-w-0">
      {entries.map(entry => (
        <div key={entry.key} className="flex flex-wrap gap-x-1.5 min-w-0">
          <dt className="font-medium text-[var(--brand-text-secondary)]">{entry.label}:</dt>
          <dd className="break-words min-w-0">{formatCustomFieldDisplayValue(entry.value, entry.def, farmZone)}</dd>
        </div>
      ))}
    </dl>
  )
}

export interface SpoolCustomFilterState {
  [key: string]: string | { start: string; end: string }
}

export function serializeSpoolCustomFilters(
  definitions: CustomFieldDefinition[],
  state: SpoolCustomFilterState,
  farmZone: string,
): Record<string, string> {
  const out: Record<string, string> = {}
  for (const def of definitions) {
    const val = state[def.key]
    if (!val) continue
    if (def.field_type === 'datetime' && typeof val === 'object') {
      let startIso = ''
      let endIso = ''
      try {
        if (val.start) startIso = farmInstant(val.start, farmZone)
        if (val.end) endIso = farmInstant(val.end, farmZone)
      } catch {
        continue
      }
      if (startIso || endIso) out[def.key] = `${startIso}|${endIso}`
    } else if (typeof val === 'string' && val.trim() !== '') {
      out[def.key] = val.trim()
    }
  }
  return out
}

export function SpoolCustomFieldFilters({
  definitions,
  state,
  onChange,
  farmZone,
}: {
  definitions: CustomFieldDefinition[]
  state: SpoolCustomFilterState
  onChange: (next: SpoolCustomFilterState) => void
  farmZone: string
}) {
  if (definitions.length === 0) return null

  const inputClass =
    'w-full min-w-0 min-h-11 sm:min-h-0 bg-[var(--brand-input-bg)] border border-[var(--brand-card-border)] rounded-md px-2.5 py-1.5 text-xs md:text-sm text-[var(--brand-text-primary)]'

  const hasActive = Object.values(state).some(v =>
    typeof v === 'string' ? v.trim() !== '' : Boolean(v?.start || v?.end),
  )

  return (
    <div className="mb-4 p-3 rounded-md border border-[var(--brand-card-border)] bg-[var(--brand-card-bg)] space-y-2 min-w-0">
      <div className="flex items-center justify-between gap-2">
        <span className="text-xs font-medium text-[var(--brand-text-secondary)]">Filter by custom fields</span>
        {hasActive && (
          <button
            type="button"
            onClick={() => onChange({})}
            className="text-xs underline text-[var(--brand-primary)] min-h-11 sm:min-h-0 px-1"
          >
            Clear custom filters
          </button>
        )}
      </div>
      <div className="grid grid-cols-1 sm:grid-cols-2 lg:grid-cols-3 gap-3 min-w-0">
        {definitions.map(def => {
          const id = `spool-filter-cf-${def.key}`
          const current = state[def.key]

          if (def.field_type === 'boolean') {
            return (
              <div key={def.key} className="min-w-0">
                <label htmlFor={id} className="block text-xs text-[var(--brand-text-muted)] mb-1">
                  {def.label}
                </label>
                <select
                  id={id}
                  value={typeof current === 'string' ? current : ''}
                  onChange={e => onChange({ ...state, [def.key]: e.target.value })}
                  className={inputClass}
                >
                  <option value="">Any</option>
                  <option value="true">Yes</option>
                  <option value="false">No</option>
                </select>
              </div>
            )
          }

          if (def.field_type === 'choice') {
            return (
              <div key={def.key} className="min-w-0">
                <label htmlFor={id} className="block text-xs text-[var(--brand-text-muted)] mb-1">
                  {def.label}
                </label>
                <select
                  id={id}
                  value={typeof current === 'string' ? current : ''}
                  onChange={e => onChange({ ...state, [def.key]: e.target.value })}
                  className={inputClass}
                >
                  <option value="">Any</option>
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
              <fieldset key={def.key} className="min-w-0 sm:col-span-2 lg:col-span-1">
                <legend className="text-xs text-[var(--brand-text-muted)] mb-1">
                  {def.label} ({farmZone})
                </legend>
                <div className="grid grid-cols-1 sm:grid-cols-2 gap-2">
                  <input
                    type="datetime-local"
                    aria-label={`${def.label} from`}
                    value={pair.start}
                    onChange={e => onChange({ ...state, [def.key]: { ...pair, start: e.target.value } })}
                    className={inputClass}
                  />
                  <input
                    type="datetime-local"
                    aria-label={`${def.label} to`}
                    value={pair.end}
                    onChange={e => onChange({ ...state, [def.key]: { ...pair, end: e.target.value } })}
                    className={inputClass}
                  />
                </div>
              </fieldset>
            )
          }

          const isNumber =
            def.field_type === 'integer' ||
            def.field_type === 'float' ||
            def.field_type === 'integer_range' ||
            def.field_type === 'float_range'
          return (
            <div key={def.key} className="min-w-0">
              <label htmlFor={id} className="block text-xs text-[var(--brand-text-muted)] mb-1">
                {def.label}
              </label>
              <input
                id={id}
                type={isNumber ? 'number' : 'text'}
                step={def.field_type === 'integer' ? '1' : isNumber ? 'any' : undefined}
                value={typeof current === 'string' ? current : ''}
                onChange={e => onChange({ ...state, [def.key]: e.target.value })}
                placeholder={isNumber ? 'Value…' : 'Contains…'}
                className={inputClass}
              />
            </div>
          )
        })}
      </div>
    </div>
  )
}
