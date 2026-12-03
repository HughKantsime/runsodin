import { useState } from 'react'
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { customFields as customFieldsApi } from '../../api/inventory'
import type { ApiError } from '../../api/client'
import type { CustomFieldDefinition, CustomFieldEntity, CustomFieldType } from '../../types/inventory'
import { getCurrentUser } from '../../permissions'
import { Button, Modal, TabBar } from '../ui'

const FIELD_TYPE_LABELS: Record<CustomFieldType, string> = {
  text: 'Text',
  integer: 'Whole number',
  integer_range: 'Whole-number range',
  float: 'Decimal number',
  float_range: 'Decimal range',
  datetime: 'Date and time',
  boolean: 'Yes / No',
  choice: 'Choice',
}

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
    mutationFn: customFieldsApi.create,
    onSuccess: () => {
      invalidate()
      setModal(null)
    },
    onError: (err: Error) => setFormError(err.message || 'Could not add the custom field.'),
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
        setFormError(err.message || 'Could not update the custom field.')
      }
    },
  })

  const reorderMutation = useMutation({
    mutationFn: async ({ first, second }: { first: { id: number; sort_order: number }; second: { id: number; sort_order: number } }) => {
      await customFieldsApi.update(first.id, { sort_order: first.sort_order })
      await customFieldsApi.update(second.id, { sort_order: second.sort_order })
    },
    onSuccess: invalidate,
  })

  const deleteMutation = useMutation({
    mutationFn: customFieldsApi.remove,
    onSuccess: () => {
      invalidate()
      setModal(null)
    },
    onError: (err: Error) => setFormError(err.message || 'Could not delete the custom field.'),
  })

  const isAdmin = principal?.role === 'admin'
  const items = fieldsQuery.data || []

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

  const handleMove = (index: number, direction: -1 | 1) => {
    const target = index + direction
    if (target < 0 || target >= items.length) return
    const current = items[index]
    const neighbor = items[target]
    const currentOrder = current.sort_order
    const neighborOrder = neighbor.sort_order
    const nextCurrentOrder = currentOrder === neighborOrder ? target : neighborOrder
    const nextNeighborOrder = currentOrder === neighborOrder ? index : currentOrder
    reorderMutation.mutate({
      first: { id: current.id, sort_order: nextCurrentOrder },
      second: { id: neighbor.id, sort_order: nextNeighborOrder },
    })
  }

  const submitCreate = (e: React.FormEvent) => {
    e.preventDefault()
    setFormError('')
    const key = keyInput.trim()
    const label = labelInput.trim()
    if (!KEY_RE.test(key)) {
      setFormError('Key must be 1 to 40 lowercase letters, digits, or underscores, starting with a letter.')
      return
    }
    if (!label || label.length > 80) {
      setFormError('Enter a label up to 80 characters.')
      return
    }
    let choices: string[] | undefined
    if (fieldType === 'choice') {
      choices = parseChoiceLines(choicesText)
      if (choices.length < 1 || choices.length > 50) {
        setFormError('Enter between 1 and 50 choices, one per line.')
        return
      }
      if (new Set(choices).size !== choices.length) {
        setFormError('Choices must be distinct.')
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
      setFormError('Enter a label up to 80 characters.')
      return
    }
    const data: { label?: string; choices?: string[]; force?: boolean } = { label }
    if (modal.field.field_type === 'choice') {
      const choices = parseChoiceLines(choicesText)
      if (choices.length < 1 || choices.length > 50) {
        setFormError('Enter between 1 and 50 choices, one per line.')
        return
      }
      if (new Set(choices).size !== choices.length) {
        setFormError('Choices must be distinct.')
        return
      }
      data.choices = choices
    }
    if (force) data.force = true
    updateMutation.mutate({ id: modal.field.id, data })
  }

  const modalTitle =
    modal?.kind === 'create'
      ? `Add ${entity} custom field`
      : modal?.kind === 'edit'
        ? 'Edit custom field'
        : 'Delete custom field'

  const inputClass =
    'w-full min-w-0 min-h-11 bg-[var(--brand-input-bg)] border border-[var(--brand-card-border)] rounded-md px-3 py-2 text-sm text-[var(--brand-text-primary)]'

  return (
    <section className="max-w-2xl min-w-0 space-y-4 border-t border-[var(--brand-card-border)] pt-6">
      <div className="flex flex-wrap items-center justify-between gap-3">
        <div className="min-w-0">
          <h2 className="text-lg font-semibold">Custom fields</h2>
          <p className="text-sm text-[var(--brand-text-muted)]">
            Define extra details to store and filter on spools and filaments.
          </p>
        </div>
        {isAdmin && (
          <Button className="min-h-11" disabled={items.length >= 30} onClick={openCreate}>
            Add custom field
          </Button>
        )}
      </div>

      <TabBar
        variant="segment"
        tabs={[
          { value: 'spool', label: 'Spools' },
          { value: 'filament', label: 'Filaments' },
        ]}
        active={entity}
        onChange={val => setEntity(val as CustomFieldEntity)}
      />

      {fieldsQuery.isLoading && <p className="text-sm text-[var(--brand-text-muted)]">Loading custom fields…</p>}
      {fieldsQuery.error && <p role="alert" className="text-sm text-red-400">{(fieldsQuery.error as Error).message}</p>}
      {reorderMutation.error && (
        <p role="alert" className="text-sm text-red-400">{(reorderMutation.error as Error).message}</p>
      )}

      {!fieldsQuery.isLoading && items.length === 0 && (
        <p className="text-sm text-[var(--brand-text-muted)]">
          No custom fields defined for {entity === 'spool' ? 'spools' : 'filaments'} yet.
        </p>
      )}

      {items.length > 0 && (
        <ul className="space-y-2">
          {items.map((field, index) => {
            const editable = field.can_edit !== false && isAdmin
            const canMoveUp = editable && index > 0 && items[index - 1].can_edit !== false
            const canMoveDown = editable && index < items.length - 1 && items[index + 1].can_edit !== false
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
                      {field.field_type === 'choice' && field.multi_choice ? ' (multiple)' : ''}
                    </span>
                    {entity === 'spool' && field.org_id === null && (
                      <span className="text-xs px-1.5 py-0.5 rounded bg-[var(--brand-input-bg)] text-[var(--brand-text-muted)]">
                        Shared
                      </span>
                    )}
                  </div>
                  {field.field_type === 'choice' && field.choices && (
                    <p className="text-xs text-[var(--brand-text-muted)] break-words">
                      Choices: {field.choices.join(', ')}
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
                      aria-label={`Move ${field.label} up`}
                      onClick={() => handleMove(index, -1)}
                    >
                      Up
                    </Button>
                    <Button
                      variant="secondary"
                      size="sm"
                      className="min-h-11 sm:min-h-0"
                      disabled={!canMoveDown || reorderMutation.isPending}
                      aria-label={`Move ${field.label} down`}
                      onClick={() => handleMove(index, 1)}
                    >
                      Down
                    </Button>
                    <Button
                      variant="secondary"
                      size="sm"
                      className="min-h-11 sm:min-h-0"
                      aria-label={`Edit ${field.label}`}
                      onClick={() => openEdit(field)}
                    >
                      Edit
                    </Button>
                    <Button
                      variant="danger"
                      size="sm"
                      className="min-h-11 sm:min-h-0"
                      aria-label={`Delete ${field.label}`}
                      onClick={() => openDelete(field)}
                    >
                      Delete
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
                  Label
                </label>
                <input
                  id="cf-label"
                  type="text"
                  maxLength={80}
                  required
                  value={labelInput}
                  onChange={e => setLabelInput(e.target.value)}
                  placeholder="Purchase order, Drying chamber…"
                  className={inputClass}
                />
              </div>
              <div>
                <label htmlFor="cf-key" className="block text-sm text-[var(--brand-text-muted)] mb-1">
                  Key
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
                  Lowercase letters, digits, and underscores, starting with a letter. Cannot be changed later.
                </p>
              </div>
              <div>
                <label htmlFor="cf-type" className="block text-sm text-[var(--brand-text-muted)] mb-1">
                  Type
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
                      Choices (one per line)
                    </label>
                    <textarea
                      id="cf-choices"
                      rows={4}
                      value={choicesText}
                      onChange={e => setChoicesText(e.target.value)}
                      placeholder={'Option A\nOption B'}
                      className={inputClass}
                    />
                  </div>
                  <label className="flex items-center gap-2 text-sm text-[var(--brand-text-secondary)] min-h-11 sm:min-h-0">
                    <input
                      type="checkbox"
                      checked={multiChoice}
                      onChange={e => setMultiChoice(e.target.checked)}
                    />
                    <span>Allow multiple choices</span>
                  </label>
                </div>
              )}
              <div data-modal-footer className="flex gap-3 pt-2">
                <Button type="button" variant="secondary" className="flex-1 min-h-11" onClick={() => setModal(null)}>
                  Cancel
                </Button>
                <Button type="submit" className="flex-1 min-h-11" disabled={createMutation.isPending}>
                  {createMutation.isPending ? 'Adding…' : 'Add field'}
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
                    Remove choices anyway
                  </Button>
                </div>
              )}
              <div className="text-xs text-[var(--brand-text-muted)] space-y-1">
                <p>Key: <code className="font-mono">{modal.field.key}</code></p>
                <p>Type: {FIELD_TYPE_LABELS[modal.field.field_type]}</p>
              </div>
              <div>
                <label htmlFor="cf-edit-label" className="block text-sm text-[var(--brand-text-muted)] mb-1">
                  Label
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
                    Choices (one per line)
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
                  Cancel
                </Button>
                <Button type="submit" className="flex-1 min-h-11" disabled={updateMutation.isPending}>
                  {updateMutation.isPending ? 'Saving…' : 'Save changes'}
                </Button>
              </div>
            </form>
          )}

          {modal.kind === 'delete' && (
            <div className="space-y-4 min-w-0">
              {formError && <p role="alert" className="text-sm text-red-400">{formError}</p>}
              <p className="text-sm text-[var(--brand-text-secondary)]">
                Delete custom field <strong>{modal.field.label}</strong> (<code className="font-mono">{modal.field.key}</code>)?
              </p>
              <p className="text-sm text-[var(--brand-text-muted)]">
                Existing spool and filament records are not rewritten. Stored values under this key will no longer be shown or accepted, and creating a field later with the same key and type will show them again.
              </p>
              <div data-modal-footer className="flex gap-3 pt-2">
                <Button type="button" variant="secondary" className="flex-1 min-h-11" onClick={() => setModal(null)}>
                  Cancel
                </Button>
                <Button
                  type="button"
                  variant="danger"
                  className="flex-1 min-h-11"
                  disabled={deleteMutation.isPending}
                  onClick={() => deleteMutation.mutate(modal.field.id)}
                >
                  {deleteMutation.isPending ? 'Deleting…' : 'Delete field'}
                </Button>
              </div>
            </div>
          )}
        </Modal>
      )}
    </section>
  )
}
