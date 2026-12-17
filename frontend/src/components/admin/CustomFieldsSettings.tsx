import { useTranslation } from '../../contexts/I18nContext'
import { useState } from 'react'
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { customFields as customFieldsApi } from '../../api/inventory'
import type { ApiError } from '../../api/client'
import type { CustomFieldDefinition, CustomFieldEntity, CustomFieldType } from '../../types/inventory'
import { getCurrentUser } from '../../permissions'
import { Button, Modal, TabBar } from '../ui'

const FIELD_TYPE_OPTIONS: CustomFieldType[] = [
  'text',
  'integer',
  'integer_range',
  'float',
  'float_range',
  'datetime',
  'boolean',
  'choice',
]

const KEY_RE = /^[a-z][a-z0-9_]{0,39}$/

type ModalState =
  | null
  | { kind: 'create' }
  | { kind: 'edit'; field: CustomFieldDefinition }
  | { kind: 'delete'; field: CustomFieldDefinition }

function parseChoiceLines(raw: string): string[] {
  return raw
    .split('\n')
    .map(line => line.trim())
    .filter(line => line.length > 0)
}

export default function CustomFieldsSettings() {
  const { t } = useTranslation()
  const FIELD_TYPE_LABELS: Record<CustomFieldType, string> = {
    text: t('labels.text'),
    integer: t('customFields.whole_number'),
    integer_range: t('customFields.whole_number_range'),
    float: t('customFields.decimal_number'),
    float_range: t('customFields.decimal_range'),
    datetime: t('customFields.date_and_time'),
    boolean: t('customFields.yes_no'),
    choice: t('customFields.choice'),
  }
  const principal = getCurrentUser()
  const client = useQueryClient()
  const [entity, setEntity] = useState<CustomFieldEntity>('spool')
  const [modal, setModal] = useState<ModalState>(null)
  const [keyInput, setKeyInput] = useState('')
  const [labelInput, setLabelInput] = useState('')
  const [fieldType, setFieldType] = useState<CustomFieldType>('text')
  const [choicesText, setChoicesText] = useState('')
  const [multiChoice, setMultiChoice] = useState(false)
  const [formError, setFormError] = useState('')
  const [forcePrompt, setForcePrompt] = useState<string | null>(null)

  const fieldsQuery = useQuery({
    queryKey: ['custom-fields', entity],
    queryFn: () => customFieldsApi.list(entity),
  })

  const invalidate = () => {
    client.invalidateQueries({ queryKey: ['custom-fields'] })
    client.invalidateQueries({ queryKey: ['spools'] })
    client.invalidateQueries({ queryKey: ['filaments'] })
  }

  const createMutation = useMutation({
    mutationFn: (data: Parameters<typeof customFieldsApi.create>[0]) => customFieldsApi.create(data),
    onSuccess: () => {
      invalidate()
      setModal(null)
    },
    onError: (err: Error) => setFormError(err.message || t('customFields.could_not_add_the_custom_field')),
  })

  const updateMutation = useMutation({
    mutationFn: ({ id, data }: { id: number; data: { label?: string; choices?: string[]; sort_order?: number; force?: boolean } }) =>
      customFieldsApi.update(id, data),
    onSuccess: () => {
      invalidate()
      setForcePrompt(null)
      setModal(null)
    },
    onError: (err: ApiError) => {
      if (err.status === 409 && err.detail && typeof err.detail === 'object' && 'count' in err.detail) {
        setForcePrompt(err.message)
        setFormError('')
      } else {
        setFormError(err.message || t('customFields.could_not_update_the_custom_field'))
      }
    },
  })

  const reorderMutation = useMutation({
    mutationFn: (order: Parameters<typeof customFieldsApi.reorder>[0]) => customFieldsApi.reorder(order),
    onSuccess: invalidate,
  })

  const deleteMutation = useMutation({
    mutationFn: (id: number) => customFieldsApi.remove(id),
    onSuccess: () => {
      invalidate()
      setModal(null)
    },
    onError: (err: Error) => setFormError(err.message || t('customFields.could_not_delete_the_custom_field')),
  })

  const isAdmin = principal?.role === 'admin'
  const items = [...(fieldsQuery.data || [])].sort((a, b) => a.sort_order - b.sort_order || a.id - b.id)

  const openCreate = () => {
    setKeyInput('')
    setLabelInput('')
    setFieldType('text')
    setChoicesText('')
    setMultiChoice(false)
    setFormError('')
    setForcePrompt(null)
    setModal({ kind: 'create' })
  }

  const openEdit = (field: CustomFieldDefinition) => {
    setLabelInput(field.label)
    setChoicesText((field.choices || []).join('\n'))
    setFormError('')
    setForcePrompt(null)
    setModal({ kind: 'edit', field })
  }

  const openDelete = (field: CustomFieldDefinition) => {
    setFormError('')
    setForcePrompt(null)
    setModal({ kind: 'delete', field })
  }

  const handleMove = (scope: CustomFieldDefinition[], index: number, direction: -1 | 1) => {
    const ids = scope.map(field => field.id)
    const target = index + direction
    ids[index] = scope[target].id
    ids[target] = scope[index].id
    reorderMutation.mutate({ entity, org_id: scope[index].org_id, ids })
  }

  const submitCreate = (e: React.FormEvent) => {
    e.preventDefault()
    setFormError('')
    const key = keyInput.trim()
    const label = labelInput.trim()
    if (!KEY_RE.test(key)) {
      setFormError(t('customFields.key_must_be_1_to_40_lowercase'))
      return
    }
    if (!label || label.length > 80) {
      setFormError(t('customFields.enter_a_label_up_to_80_characters'))
      return
    }
    let choices: string[] | undefined
    if (fieldType === 'choice') {
      choices = parseChoiceLines(choicesText)
      if (choices.length < 1 || choices.length > 50) {
        setFormError(t('customFields.enter_between_1_and_50_choices_one_label'))
        return
      }
      if (new Set(choices).size !== choices.length) {
        setFormError(t('customFields.choices_must_be_distinct'))
        return
      }
    }
    const nextOrder = items.length > 0 ? Math.max(...items.map(i => i.sort_order)) + 1 : 0
    createMutation.mutate({
      entity,
      key,
      label,
      field_type: fieldType,
      ...(fieldType === 'choice' ? { choices, multi_choice: multiChoice } : {}),
      sort_order: nextOrder,
    })
  }

  const submitEdit = (force = false) => {
    if (modal?.kind !== 'edit') return
    setFormError('')
    const label = labelInput.trim()
    if (!label || label.length > 80) {
      setFormError(t('customFields.enter_a_label_up_to_80_characters'))
      return
    }
    const data: { label?: string; choices?: string[]; force?: boolean } = { label }
    if (modal.field.field_type === 'choice') {
      const choices = parseChoiceLines(choicesText)
      if (choices.length < 1 || choices.length > 50) {
        setFormError(t('customFields.enter_between_1_and_50_choices_one_label'))
        return
      }
      if (new Set(choices).size !== choices.length) {
        setFormError(t('customFields.choices_must_be_distinct'))
        return
      }
      data.choices = choices
    }
    if (force) data.force = true
    updateMutation.mutate({ id: modal.field.id, data })
  }

  const [beforeLabel, betweenFields, afterKey] = t('customFields.delete_custom_field_label_key', { label: '{label}', key: '{key}' }).split(/\{(?:label|key)\}/)
  const modalTitle =
    modal?.kind === 'create'
      ? (entity === 'spool' ? t('customFields.add_spool_custom_field') : t('customFields.add_filament_custom_field'))
      : modal?.kind === 'edit'
        ? t('customFields.edit_custom_field')
        : t('customFields.delete_custom_field')

  const inputClass =
    'w-full min-w-0 min-h-11 bg-[var(--brand-input-bg)] border border-[var(--brand-card-border)] rounded-md px-3 py-2 text-sm text-[var(--brand-text-primary)]'

  return (
    <section className="max-w-2xl min-w-0 space-y-4 border-t border-[var(--brand-card-border)] pt-6">
      <div className="flex flex-wrap items-center justify-between gap-3">
        <div className="min-w-0">
          <h2 className="text-lg font-semibold">{t('spoolImport.custom')}</h2>
          <p className="text-sm text-[var(--brand-text-muted)]">
            {t('customFields.define_extra_details_to_store_and_filter')}
          </p>
        </div>
        {isAdmin && (
          <Button className="min-h-11" disabled={items.length >= 30} onClick={openCreate}>
            {t('customFields.add_custom_field')}
          </Button>
        )}
      </div>

      <TabBar
        variant="segment"
        tabs={[
          { value: 'spool', label: t('nav.spools') },
          { value: 'filament', label: t('floor.filaments') },
        ]}
        active={entity}
        onChange={val => setEntity(val as CustomFieldEntity)}
      />

      {fieldsQuery.isLoading && <p className="text-sm text-[var(--brand-text-muted)]">{t('customFields.loading_custom_fields')}</p>}
      {fieldsQuery.error && <p role="alert" className="text-sm text-red-400">{(fieldsQuery.error as Error).message}</p>}
      {reorderMutation.error && (
        <p role="alert" className="text-sm text-red-400">{(reorderMutation.error as Error).message}</p>
      )}

      {!fieldsQuery.isLoading && items.length === 0 && (
        <p className="text-sm text-[var(--brand-text-muted)]">
          {entity === 'spool' ? t('customFields.no_custom_fields_defined_for_spools_yet') : t('customFields.no_custom_fields_defined_for_filaments_yet')}
        </p>
      )}

      {items.length > 0 && (
        <ul className="space-y-2">
          {items.map(field => {
            const scope = items.filter(item => item.org_id === field.org_id)
            const index = scope.indexOf(field)
            const editable = field.can_edit !== false && isAdmin
            const canMoveUp = editable && index > 0
            const canMoveDown = editable && index < scope.length - 1
            return (
              <li
                key={field.id}
                className="flex flex-col sm:flex-row sm:items-center justify-between gap-3 p-3 rounded-md border border-[var(--brand-card-border)] bg-[var(--brand-card-bg)] min-w-0"
              >
                <div className="min-w-0 flex-1 space-y-1">
                  <div className="flex flex-wrap items-center gap-2">
                    <span className="font-medium text-sm text-[var(--brand-text-primary)] break-words">
                      {field.label}
                    </span>
                    <code className="text-xs px-1.5 py-0.5 rounded bg-[var(--brand-input-bg)] text-[var(--brand-text-muted)] break-all">
                      {field.key}
                    </code>
                    <span className="text-xs px-1.5 py-0.5 rounded bg-[var(--brand-input-bg)] text-[var(--brand-text-secondary)]">
                      {FIELD_TYPE_LABELS[field.field_type]}
                      {field.field_type === 'choice' && field.multi_choice ? t('customFields.multiple') : ''}
                    </span>
                    {entity === 'spool' && field.org_id === null && (
                      <span className="text-xs px-1.5 py-0.5 rounded bg-[var(--brand-input-bg)] text-[var(--brand-text-muted)]">
                        {t('customFields.shared')}
                      </span>
                    )}
                  </div>
                  {field.field_type === 'choice' && field.choices && (
                    <p className="text-xs text-[var(--brand-text-muted)] break-words">
                      {t('customFields.choices_choices', { choices: t.locale === 'en' ? field.choices.join(', ') : new Intl.ListFormat(t.locale).format(field.choices.map(String)) })}
                    </p>
                  )}
                </div>

                {editable && (
                  <div className="flex flex-wrap items-center gap-2 shrink-0">
                    <Button
                      variant="secondary"
                      size="sm"
                      className="min-h-11 sm:min-h-0"
                      disabled={!canMoveUp || reorderMutation.isPending}
                      aria-label={t('customFields.move_label_up', { label: field.label })}
                      onClick={() => handleMove(scope, index, -1)}
                    >
                      {t('customFields.up')}
                    </Button>
                    <Button
                      variant="secondary"
                      size="sm"
                      className="min-h-11 sm:min-h-0"
                      disabled={!canMoveDown || reorderMutation.isPending}
                      aria-label={t('customFields.move_label_down', { label: field.label })}
                      onClick={() => handleMove(scope, index, 1)}
                    >
                      {t('customFields.down')}
                    </Button>
                    <Button
                      variant="secondary"
                      size="sm"
                      className="min-h-11 sm:min-h-0"
                      aria-label={t('customFields.edit_label', { label: field.label })}
                      onClick={() => openEdit(field)}
                    >
                      {t('common.edit')}
                    </Button>
                    <Button
                      variant="danger"
                      size="sm"
                      className="min-h-11 sm:min-h-0"
                      aria-label={t('customFields.delete_label', { label: field.label })}
                      onClick={() => openDelete(field)}
                    >
                      {t('common.delete')}
                    </Button>
                  </div>
                )}
              </li>
            )
          })}
        </ul>
      )}

      {modal && (
        <Modal isOpen={true} onClose={() => setModal(null)} title={modalTitle} size="md">
          {modal.kind === 'create' && (
            <form onSubmit={submitCreate} className="space-y-4 min-w-0">
              {formError && <p role="alert" className="text-sm text-red-400">{formError}</p>}
              <div>
                <label htmlFor="cf-label" className="block text-sm text-[var(--brand-text-muted)] mb-1">
                  {t('customFields.label')}
                </label>
                <input
                  id="cf-label"
                  type="text"
                  maxLength={80}
                  required
                  value={labelInput}
                  onChange={e => setLabelInput(e.target.value)}
                  placeholder={t('customFields.purchase_order_drying_chamber')}
                  className={inputClass}
                />
              </div>
              <div>
                <label htmlFor="cf-key" className="block text-sm text-[var(--brand-text-muted)] mb-1">
                  {t('customFields.key')}
                </label>
                <input
                  id="cf-key"
                  type="text"
                  maxLength={40}
                  required
                  value={keyInput}
                  onChange={e => setKeyInput(e.target.value)}
                  placeholder="purchase_order"
                  className={`${inputClass} font-mono`}
                />
                <p className="text-xs text-[var(--brand-text-muted)] mt-1">
                  {t('customFields.lowercase_letters_digits_and_underscores_starting_with')}
                </p>
              </div>
              <div>
                <label htmlFor="cf-type" className="block text-sm text-[var(--brand-text-muted)] mb-1">
                  {t('common.type')}
                </label>
                <select
                  id="cf-type"
                  value={fieldType}
                  onChange={e => setFieldType(e.target.value as CustomFieldType)}
                  className={inputClass}
                >
                  {FIELD_TYPE_OPTIONS.map(t => (
                    <option key={t} value={t}>{FIELD_TYPE_LABELS[t]}</option>
                  ))}
                </select>
              </div>
              {fieldType === 'choice' && (
                <div className="space-y-3">
                  <div>
                    <label htmlFor="cf-choices" className="block text-sm text-[var(--brand-text-muted)] mb-1">
                      {t('customFields.choices_one_per_line')}
                    </label>
                    <textarea
                      id="cf-choices"
                      rows={4}
                      value={choicesText}
                      onChange={e => setChoicesText(e.target.value)}
                      placeholder={t('customFields.option_a_option_b')}
                      className={inputClass}
                    />
                  </div>
                  <label className="flex items-center gap-2 text-sm text-[var(--brand-text-secondary)] min-h-11 sm:min-h-0">
                    <input
                      type="checkbox"
                      checked={multiChoice}
                      onChange={e => setMultiChoice(e.target.checked)}
                    />
                    <span>{t('customFields.allow_multiple_choices')}</span>
                  </label>
                </div>
              )}
              <div data-modal-footer className="flex gap-3 pt-2">
                <Button type="button" variant="secondary" className="flex-1 min-h-11" onClick={() => setModal(null)}>
                  {t('common.cancel')}
                </Button>
                <Button type="submit" className="flex-1 min-h-11" disabled={createMutation.isPending}>
                  {createMutation.isPending ? t('customFields.adding') : t('customFields.add_field')}
                </Button>
              </div>
            </form>
          )}

          {modal.kind === 'edit' && (
            <form
              onSubmit={e => {
                e.preventDefault()
                submitEdit(false)
              }}
              className="space-y-4 min-w-0"
            >
              {formError && <p role="alert" className="text-sm text-red-400">{formError}</p>}
              {forcePrompt && (
                <div role="alert" className="p-3 rounded-md border border-amber-500/40 bg-amber-500/10 space-y-2">
                  <p className="text-sm text-amber-200">{forcePrompt}</p>
                  <Button
                    type="button"
                    variant="warning"
                    className="min-h-11"
                    disabled={updateMutation.isPending}
                    onClick={() => submitEdit(true)}
                  >
                    {t('customFields.remove_choices_anyway')}
                  </Button>
                </div>
              )}
              <div className="text-xs text-[var(--brand-text-muted)] space-y-1">
                <p>{t('customFields.key_2')} <code className="font-mono">{modal.field.key}</code></p>
                <p>{t('customFields.type')} {FIELD_TYPE_LABELS[modal.field.field_type]}</p>
              </div>
              <div>
                <label htmlFor="cf-edit-label" className="block text-sm text-[var(--brand-text-muted)] mb-1">
                  {t('customFields.label')}
                </label>
                <input
                  id="cf-edit-label"
                  type="text"
                  maxLength={80}
                  required
                  value={labelInput}
                  onChange={e => setLabelInput(e.target.value)}
                  className={inputClass}
                />
              </div>
              {modal.field.field_type === 'choice' && (
                <div>
                  <label htmlFor="cf-edit-choices" className="block text-sm text-[var(--brand-text-muted)] mb-1">
                    {t('customFields.choices_one_per_line')}
                  </label>
                  <textarea
                    id="cf-edit-choices"
                    rows={4}
                    value={choicesText}
                    onChange={e => {
                      setChoicesText(e.target.value)
                      setForcePrompt(null)
                    }}
                    className={inputClass}
                  />
                </div>
              )}
              <div data-modal-footer className="flex gap-3 pt-2">
                <Button type="button" variant="secondary" className="flex-1 min-h-11" onClick={() => setModal(null)}>
                  {t('common.cancel')}
                </Button>
                <Button type="submit" className="flex-1 min-h-11" disabled={updateMutation.isPending}>
                  {updateMutation.isPending ? t('common.saving') : t('customFields.save_changes')}
                </Button>
              </div>
            </form>
          )}

          {modal.kind === 'delete' && (
            <div className="space-y-4 min-w-0">
              {formError && <p role="alert" className="text-sm text-red-400">{formError}</p>}
              <p className="text-sm text-[var(--brand-text-secondary)]">
                {beforeLabel}<strong>{modal.field.label}</strong>{betweenFields}<code className="font-mono">{modal.field.key}</code>{afterKey}
              </p>
              <p className="text-sm text-[var(--brand-text-muted)]">
                {t('customFields.existing_spool_and_filament_records_are_not')}
              </p>
              <div data-modal-footer className="flex gap-3 pt-2">
                <Button type="button" variant="secondary" className="flex-1 min-h-11" onClick={() => setModal(null)}>
                  {t('common.cancel')}
                </Button>
                <Button
                  type="button"
                  variant="danger"
                  className="flex-1 min-h-11"
                  disabled={deleteMutation.isPending}
                  onClick={() => deleteMutation.mutate(modal.field.id)}
                >
                  {deleteMutation.isPending ? t('customFields.deleting') : t('customFields.delete_field')}
                </Button>
              </div>
            </div>
          )}
        </Modal>
      )}
    </section>
  )
}
