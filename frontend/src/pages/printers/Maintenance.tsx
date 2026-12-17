import { requestMessage } from '../../i18n/requestError'
import type { Translate } from '../../i18n/translate'
import { useTranslation } from '../../contexts/I18nContext'
import { useMoney } from '../../contexts/DisplayCurrency'
import PrinterNumber from '../../components/ui/PrinterNumber'
import PageState from '../../components/ui/PageState'
import Table from '../../components/ui/Table'
import { useState } from 'react'
import { useQuery, useMutation, useQueryClient } from '@tanstack/react-query'
import {
  Wrench, AlertTriangle, CheckCircle, Clock, Plus, X, Trash2,
  Edit2, ChevronDown, ChevronRight, History, Settings, Activity,
  AlertCircle, Calendar
} from 'lucide-react'
import toast from 'react-hot-toast'
import { maintenance } from '../../api'
import type { MaintenanceTarget, MaintenanceTask } from '../../types/printer'
import { useMediaQuery } from '../../hooks/useMediaQuery'
import ConfirmModal from '../../components/shared/ConfirmModal'
import { PageHeader, Button, EmptyState, ProgressBar as SharedProgressBar, TabBar } from '../../components/ui'
import { DialogSurface } from '../../components/ui'
import { parseServerDate } from '../../utils/shared'

const STATUS_COLORS = {
  ok: { bg: 'bg-green-500/10', border: 'border-green-500/30', text: 'text-green-400', dot: 'bg-green-400' },
  due_soon: { bg: 'bg-yellow-500/10', border: 'border-yellow-500/30', text: 'text-yellow-400', dot: 'bg-yellow-400' },
  overdue: { bg: 'bg-red-500/10', border: 'border-red-500/30', text: 'text-red-400', dot: 'bg-red-400' },
}

export function maintenanceLabel(status: string, t: Translate) {
  switch (status) {
    case 'ok': return t('service.good')
    case 'due_soon': return t('service.due_soon')
    case 'overdue': return t('maintenance.overdue')
    default: return status
  }
}


function StatusBadge({ status }) {
  const { t } = useTranslation()
  const c = STATUS_COLORS[status] || STATUS_COLORS.ok
  return (
    <span className={`inline-flex items-center gap-1.5 px-2 py-0.5 rounded-full text-xs font-medium ${c.bg} ${c.text}`}>
      <span className={`w-1.5 h-1.5 rounded-full ${c.dot}`} />
      {maintenanceLabel(status, t)}
    </span>
  )
}

function MaintenanceProgressBar({ percent, status }) {
  const color = status === 'overdue' ? 'red' : status === 'due_soon' ? 'yellow' : 'green'
  return <SharedProgressBar value={percent} color={color} size="sm" />
}

/* ======================== Log Maintenance Modal ======================== */

function localDateString(date = new Date()) {
  return `${date.getFullYear()}-${String(date.getMonth() + 1).padStart(2, '0')}-${String(date.getDate()).padStart(2, '0')}`
}

const MIN_SERVICE_DATE = '2020-01-01'

function LogMaintenanceModal({ printer, task, onClose, onSave, saving }) {
  const { t } = useTranslation()
  const today = localDateString()
  const [form, setForm] = useState({
    task_name: task?.task_name || '',
    performed_on: today,
    performed_by: '',
    cost: '',
    downtime_minutes: '',
    notes: '',
  })
  const set = (k, v) => setForm(p => ({ ...p, [k]: v }))

  const localNoon = (day: string) => {
    const [y, m, d] = day.split('-').map(Number)
    return new Date(y, m - 1, d, 12, 0, 0).toISOString()
  }
  const handleSubmit = () => {
    onSave({
      printer_id: printer.printer_id,
      task_id: task?.task_id || null,
      task_name: form.task_name,
      performed_by: form.performed_by || null,
      cost: parseFloat(form.cost) || 0,
      downtime_minutes: parseInt(form.downtime_minutes) || 0,
      notes: form.notes || null,
      // Today (the default) is sent as nothing, so the server stamps the exact time.
      // A past day is sent as noon local time on that day, with the offset, so the
      // server does not read a bare date as midnight UTC (up to a day off).
      ...(form.performed_on && form.performed_on !== today ? { performed_at: localNoon(form.performed_on) } : {}),
    })
  }
  const dateOk = !form.performed_on || (form.performed_on <= today && form.performed_on >= MIN_SERVICE_DATE)

  return (
    <div className="fixed inset-0 bg-black/50 flex items-center justify-center z-50">
      <DialogSurface role="dialog" aria-modal="true" aria-labelledby="log-maintenance-modal-title" className="bg-[var(--brand-card-bg)] border border-[var(--brand-card-border)] rounded-md p-6 w-full max-w-md">
        <div className="flex justify-between items-center mb-4">
          <h3 id="log-maintenance-modal-title" className="text-lg font-display font-bold text-[var(--brand-text-primary)]">{t('service.log_maintenance')}</h3>
          <button onClick={onClose} aria-label={t('service.close_log_maintenance_dialog')} className="text-[var(--brand-text-secondary)] hover:text-[var(--brand-text-primary)]"><X size={20} aria-hidden="true" /></button>
        </div>
        <div className="text-sm text-[var(--brand-text-secondary)] mb-4">
          <span className="text-[var(--brand-text-primary)] font-medium">{printer.printer_name}</span> — {task?.task_name || t('service.custom_task')}
        </div>
        <div className="space-y-3">
          {!task && (
            <div>
              <label className="block text-xs text-[var(--brand-text-secondary)] mb-1">{t('service.task_name')}</label>
              <input className="w-full bg-[var(--brand-input-bg)] border border-[var(--brand-card-border)] rounded-md px-3 py-2 text-[var(--brand-text-primary)] text-sm"
                value={form.task_name} onChange={e => set('task_name', e.target.value)} placeholder={t('service.e_g_nozzle_change')} />
            </div>
          )}
          <div>
            <label htmlFor="log-maintenance-date" className="block text-xs text-[var(--brand-text-secondary)] mb-1">{t('service.date_performed')}</label>
            <input id="log-maintenance-date" type="date" min={MIN_SERVICE_DATE} max={today}
              className="w-full bg-[var(--brand-input-bg)] border border-[var(--brand-card-border)] rounded-md px-3 py-2 text-[var(--brand-text-primary)] text-sm"
              value={form.performed_on} onChange={e => set('performed_on', e.target.value)} />
            {!dateOk && <p className="text-xs text-red-400 mt-1">{t('service.pick_a_date_from_2020_01')}</p>}
          </div>
          <div>
            <label className="block text-xs text-[var(--brand-text-secondary)] mb-1">{t('service.performed_by')}</label>
            <input className="w-full bg-[var(--brand-input-bg)] border border-[var(--brand-card-border)] rounded-md px-3 py-2 text-[var(--brand-text-primary)] text-sm"
              value={form.performed_by} onChange={e => set('performed_by', e.target.value)} placeholder={t('common.name')} />
          </div>
          <div className="grid grid-cols-2 gap-3">
            <div>
              <label className="block text-xs text-[var(--brand-text-secondary)] mb-1">{t('models.cost')}</label>
              <input type="number" step="0.01" className="w-full bg-[var(--brand-input-bg)] border border-[var(--brand-card-border)] rounded-md px-3 py-2 text-[var(--brand-text-primary)] text-sm"
                value={form.cost} onChange={e => set('cost', e.target.value)} placeholder="0.00" />
            </div>
            <div>
              <label className="block text-xs text-[var(--brand-text-secondary)] mb-1">{t('service.downtime_min')}</label>
              <input type="number" className="w-full bg-[var(--brand-input-bg)] border border-[var(--brand-card-border)] rounded-md px-3 py-2 text-[var(--brand-text-primary)] text-sm"
                value={form.downtime_minutes} onChange={e => set('downtime_minutes', e.target.value)} placeholder="0" />
            </div>
          </div>
          <div>
            <label className="block text-xs text-[var(--brand-text-secondary)] mb-1">{t('common.notes')}</label>
            <textarea className="w-full bg-[var(--brand-input-bg)] border border-[var(--brand-card-border)] rounded-md px-3 py-2 text-[var(--brand-text-primary)] text-sm" rows={3}
              value={form.notes} onChange={e => set('notes', e.target.value)} placeholder={t('service.any_notes_about_this_service')} />
          </div>
        </div>
        <div className="flex gap-2 mt-5">
          <button onClick={onClose} className="flex-1 bg-[var(--brand-input-bg)] text-[var(--brand-text-secondary)] px-4 py-2 rounded-md text-sm hover:bg-[var(--brand-card-border)]">{t('common.cancel')}</button>
          <button onClick={handleSubmit} disabled={!form.task_name || saving || !dateOk}
            className="flex-1 bg-[var(--brand-primary)] text-white px-4 py-2 rounded-md text-sm hover:brightness-110 disabled:opacity-40">
            {saving ? t('jobForm.saving') : t('service.log_service')}
          </button>
        </div>
      </DialogSurface>
    </div>
  )
}

/* ======================== Task Template Form ======================== */

const targets = (t: Translate) => ({ all: t('jobs.printers'), models: t('service.chosen_models'), printers: t('service.chosen_printers') })

function hiddenPrinterLabel(count: number, t: Translate) {
  return t('service.count_not_visible_to_you', { count })
}

function targetLabel(task: MaintenanceTask, t: Translate) {
  const targetChoices = targets(t)
  if (task.applies_to && !Object.prototype.hasOwnProperty.call(targetChoices, task.applies_to)) return task.applies_to
  const summary = task.applies_to_summary
  let label: string = targetChoices.all
  if (task.applies_to === 'models') label = t('service.models_value', { value: task.applies_to_values?.join(t.locale === 'ja' ? '、' : ', ') })
  else if (task.applies_to === 'printers') {
    const names = summary?.printer_names?.join(t.locale === 'ja' ? '、' : ', ')
    if (!names && summary?.hidden_printer_count) return t('service.printers_value', { value: hiddenPrinterLabel(summary.hidden_printer_count, t) })
    label = t('service.printers_value', { value: names || t('service.no_printers') })
  }
  else if (task.printer_model_filter) label = t('service.model_contains_printer_model_filter', { printer_model_filter: task.printer_model_filter })
  if (!summary || (task.applies_to === 'printers' && !summary.count)) return label
  const hidden = summary.hidden_printer_count ? ' ' + hiddenPrinterLabel(summary.hidden_printer_count, t) : ''
  return `${label} · ${summary.count === 0 ? t('service.no_printers') : t('service.count_printers', { count: summary.count })}${hidden}`
}

function TaskForm({ task, printers, onSave, onCancel, saving }: {
  task?: MaintenanceTask
  printers: Awaited<ReturnType<typeof maintenance.getStatus>>
  onSave: (data: Parameters<typeof maintenance.createTask>[0]) => void
  onCancel: () => void
  saving: boolean
}) {
  const { t } = useTranslation()
  const targetChoices = targets(t)
  const [mode, setMode] = useState<MaintenanceTarget | 'legacy'>(task?.applies_to ?? (task?.printer_model_filter ? 'legacy' : 'all'))
  const [values, setValues] = useState<(string | number)[]>(task?.applies_to_values ?? [])
  const [targetChanged, setTargetChanged] = useState(false)
  const [selectionError, setSelectionError] = useState(false)
  const hiddenCount = task?.applies_to_summary?.hidden_printer_count ?? 0
  const models = new Map<string, string>()
  for (const name of [...values, ...printers.map(p => p.printer_model)]) {
    if (typeof name === 'string' && name.trim() && !models.has(name.trim().toLowerCase())) {
      models.set(name.trim().toLowerCase(), name.trim())
    }
  }
  const printerOptions = printers.map(p => ({ value: p.printer_id, label: [p.printer_name, p.printer_model].filter(Boolean).join(' — ') }))
  // Status lists active printers. Keep previously selected inactive printers available to uncheck.
  if (task?.applies_to === 'printers') {
    task.applies_to_values?.forEach((id, index) => {
      if (typeof id === 'number' && !printerOptions.some(p => p.value === id)) {
        printerOptions.push({ value: id, label: task.applies_to_summary?.printer_names?.[index] ?? t('spools.printer', { id }) })
      }
    })
  }
  const modelKey = (name: string | number) => typeof name === 'string' ? name.trim().toLowerCase() : name
  const chooseMode = (next: MaintenanceTarget) => {
    setMode(next)
    setValues([])
    setTargetChanged(true)
    setSelectionError(false)
  }
  const toggle = (value: string | number, checked: boolean) => {
    setValues(current => checked ? [...current, value] : current.filter(v => modelKey(v) !== modelKey(value)))
    setTargetChanged(true)
    setSelectionError(false)
  }
  const [form, setForm] = useState({
    name: task?.name || '',
    description: task?.description || '',
    interval_print_hours: task?.interval_print_hours ?? '',
    interval_days: task?.interval_days ?? '',
    interval_print_count: task?.interval_print_count ?? '',
    interval_filament_g: task?.interval_filament_g ?? '',
    estimated_cost: task?.estimated_cost ?? 0,
    estimated_downtime_min: task?.estimated_downtime_min ?? 30,
  })
  const set = (k, v) => setForm(p => ({ ...p, [k]: v }))

  const count = form.interval_print_count === '' ? null : Number(form.interval_print_count)
  const grams = form.interval_filament_g === '' ? null : Number(form.interval_filament_g)
  const invalidCount = count !== null && (!Number.isInteger(count) || count < 1 || count > 2147483647)
  const invalidGrams = grams !== null && (!Number.isFinite(grams) || grams <= 0)
  const handleSubmit = () => {
    const saveTarget = !task || targetChanged
    if (saveTarget && (mode === 'models' || mode === 'printers') && !values.length && !hiddenCount) {
      setSelectionError(true)
      return
    }
    onSave({
      name: form.name,
      description: form.description || null,
      ...(saveTarget && mode !== 'legacy' ? { applies_to: mode, applies_to_values: mode === 'all' ? null : values } : {}),
      interval_print_hours: form.interval_print_hours !== '' ? parseFloat(String(form.interval_print_hours)) : null,
      interval_days: form.interval_days !== '' ? parseInt(String(form.interval_days)) : null,
      interval_print_count: count,
      interval_filament_g: grams,
      estimated_cost: parseFloat(String(form.estimated_cost)) || 0,
      estimated_downtime_min: parseInt(String(form.estimated_downtime_min)) || 30,
    })
  }

  return (
    <div className="bg-[var(--brand-input-bg)]/50 border border-[var(--brand-card-border)] rounded-md p-4 space-y-3">
      <div className="grid grid-cols-1 sm:grid-cols-2 gap-3">
        <div className="sm:col-span-2">
          <label className="block text-xs text-[var(--brand-text-secondary)] mb-1">{t('service.task_name_2')}</label>
          <input className="w-full bg-[var(--brand-input-bg)] border border-[var(--brand-card-border)] rounded-md px-3 py-2 text-[var(--brand-text-primary)] text-sm"
            value={form.name} onChange={e => set('name', e.target.value)} placeholder={t('service.e_g_nozzle_change')} />
        </div>
        <div className="sm:col-span-2">
          <label className="block text-xs text-[var(--brand-text-secondary)] mb-1">{t('product.description')}</label>
          <input className="w-full bg-[var(--brand-input-bg)] border border-[var(--brand-card-border)] rounded-md px-3 py-2 text-[var(--brand-text-primary)] text-sm"
            value={form.description} onChange={e => set('description', e.target.value)} placeholder={t('service.what_this_maintenance_involves')} />
        </div>
        <fieldset className="sm:col-span-2 min-w-0 text-sm">
          <legend className="text-xs text-[var(--brand-text-secondary)] mb-1">{t('service.applies_to')}</legend>
          {mode === 'legacy' && <p className="mb-2 break-words">{t('service.model_name_contains_printer_model_filter', { printer_model_filter: task.printer_model_filter })}
            <span className="block text-[var(--brand-text-secondary)]">{task.applies_to_summary?.printer_names?.join(t.locale === 'ja' ? '、' : ', ') || t('service.no_printers')}</span>
          </p>}
          {hiddenCount > 0 && <p className="mb-2">
            {t('service.count_not_visible_to_you_this', { count: hiddenCount })}
          </p>}
          <div className="flex flex-wrap gap-x-4 gap-y-1">
            {(Object.keys(targetChoices) as MaintenanceTarget[]).map(choice => (
              <label key={choice} className="flex items-center gap-2 py-1">
                <input type="radio" name="maintenance-target" disabled={hiddenCount > 0} checked={mode === choice} onChange={() => chooseMode(choice)} />
                {targetChoices[choice]}
              </label>
            ))}
          </div>
          {(mode === 'models' || mode === 'printers') && <div className="mt-2 max-h-48 overflow-y-auto space-y-1">
            {(mode === 'models' ? [...models.values()].sort().map(value => ({ value, label: value }))
              : printerOptions
            ).map(({ value, label }) => (
              <label key={value} className="flex items-center gap-2 break-all py-1">
                <input type="checkbox" checked={values.some(v => modelKey(v) === modelKey(value))}
                  onChange={e => toggle(value, e.target.checked)} />
                {label}
              </label>
            ))}
          </div>}
          {selectionError && <p role="alert" className="mt-1 text-sm text-red-400">
            {mode === 'models' ? t('service.choose_at_least_one_model') : t('service.choose_at_least_one_printer')}
          </p>}
        </fieldset>
        <div>
          <label className="block text-xs text-[var(--brand-text-secondary)] mb-1">{t('service.interval_print_hours')}</label>
          <input type="number" className="w-full bg-[var(--brand-input-bg)] border border-[var(--brand-card-border)] rounded-md px-3 py-2 text-[var(--brand-text-primary)] text-sm"
            value={form.interval_print_hours} onChange={e => set('interval_print_hours', e.target.value)} placeholder={t('service.e_g_500')} />
        </div>
        <div>
          <label className="block text-xs text-[var(--brand-text-secondary)] mb-1">{t('service.interval_calendar_days')}</label>
          <input type="number" className="w-full bg-[var(--brand-input-bg)] border border-[var(--brand-card-border)] rounded-md px-3 py-2 text-[var(--brand-text-primary)] text-sm"
            value={form.interval_days} onChange={e => set('interval_days', e.target.value)} placeholder={t('service.e_g_90')} />
        </div>
        <label className="block text-xs text-[var(--brand-text-secondary)]">
          {t('service.every_n_prints')}
          <input type="number" min="1" step="1" className="mt-1 w-full bg-[var(--brand-input-bg)] border border-[var(--brand-card-border)] rounded-md px-3 py-2 text-[var(--brand-text-primary)] text-sm"
            value={form.interval_print_count} onChange={e => set('interval_print_count', e.target.value)} />
        </label>
        <label className="block text-xs text-[var(--brand-text-secondary)]">
          {t('service.every_n_grams_of_filament')}
          <input type="number" min="0" step="any" className="mt-1 w-full bg-[var(--brand-input-bg)] border border-[var(--brand-card-border)] rounded-md px-3 py-2 text-[var(--brand-text-primary)] text-sm"
            value={form.interval_filament_g} onChange={e => set('interval_filament_g', e.target.value)} />
        </label>
        <div>
          <label className="block text-xs text-[var(--brand-text-secondary)] mb-1">{t('service.est_cost')}</label>
          <input type="number" step="0.01" className="w-full bg-[var(--brand-input-bg)] border border-[var(--brand-card-border)] rounded-md px-3 py-2 text-[var(--brand-text-primary)] text-sm"
            value={form.estimated_cost} onChange={e => set('estimated_cost', e.target.value)} />
        </div>
      </div>
      {invalidCount && <p role="alert">{t('service.enter_a_whole_number_of_prints')}</p>}
      {invalidGrams && <p role="alert">{t('service.enter_a_filament_weight_greater_than')}</p>}
      <div className="flex gap-2 pt-1">
        <button onClick={onCancel} className="bg-[var(--brand-input-bg)] text-[var(--brand-text-secondary)] px-4 py-2 rounded-md text-sm hover:bg-[var(--brand-card-border)]">{t('common.cancel')}</button>
        <button onClick={handleSubmit} disabled={!form.name || saving || invalidCount || invalidGrams}
          className="bg-[var(--brand-primary)] text-white px-4 py-2 rounded-md text-sm hover:brightness-110 disabled:opacity-40">
          {saving ? t('jobForm.saving') : task ? t('service.update_task') : t('service.create_task')}
        </button>
      </div>
    </div>
  )
}

/* ======================== Printer Status Card ======================== */

function RateWindow({ days, counts }) {
  const { t } = useTranslation()
  const total = counts.completed + counts.did_not_complete
  const high = days === 30 && total >= 5 && counts.did_not_complete / total >= 0.2
  return <span className="block">
    {total === 0 ? t('service.last_count_days_no_finished_prints', { count: days }) :
      t('service.last_count_days_did_not_complete', { count: days, did_not_complete: counts.did_not_complete, total, rate_percent: counts.rate_percent, failed: counts.failed, stopped: counts.stopped })}
    {high && <strong className="ml-1 text-amber-400">{t('ams.high')}</strong>}
  </span>
}

function PrinterCard({ printer, onLogMaintenance }) {
  const { t, formatLocale } = useTranslation()
  const [expanded, setExpanded] = useState(printer.overall_status !== 'ok')
  const compact = useMediaQuery('(max-width: 639px)')
  const colors = STATUS_COLORS[printer.overall_status] || STATUS_COLORS.ok

  return (
    <div data-layout={compact ? 'stacked' : 'row'} className={`border ${colors.border} rounded-md overflow-hidden`}>
      <div className={`flex ${compact ? 'flex-col items-start gap-2' : 'items-center justify-between'} p-4 cursor-pointer hover:bg-[var(--brand-input-bg)]/50 ${colors.bg}`}
        onClick={() => setExpanded(!expanded)}>
        <div className="flex items-center gap-3">
          {expanded ? <ChevronDown size={16} className="text-[var(--brand-text-secondary)]" /> : <ChevronRight size={16} className="text-[var(--brand-text-secondary)]" />}
          <div>
            <span className="font-medium text-[var(--brand-text-primary)]">{printer.printer_name}</span>
            {printer.printer_model && <span className="text-[var(--brand-text-muted)] text-sm ml-2">{printer.printer_model}</span>}
          </div>
        </div>
        <div className={compact ? 'flex flex-wrap items-center gap-x-3 gap-y-1 pl-7' : 'flex flex-wrap items-center gap-3'}>
          <span className="text-xs text-[var(--brand-text-secondary)] font-mono">{t('service.total_print_hours_h_printed', { total_print_hours: printer.total_print_hours })}</span>
          {printer.total_print_count != null && (
            <span className="text-xs text-[var(--brand-text-secondary)] font-mono hidden sm:inline">{t('setupPrinter.count_prints', { count: printer.total_print_count })}</span>
          )}
          {printer.prints_since_maintenance != null && (
            <span className="text-xs text-[var(--brand-text-secondary)] font-mono" title={t('service.care_counter_prints_and_print_hours')}>
              {t('service.count_prints_value_h_since_service', { count: printer.prints_since_maintenance, value: printer.hours_since_maintenance ?? 0 })}
            </span>
          )}
          {printer.failure_rate && (
            <span className="basis-full text-xs text-[var(--brand-text-secondary)] font-mono">
              <RateWindow days={30} counts={printer.failure_rate.last_30_days} />
              <RateWindow days={90} counts={printer.failure_rate.last_90_days} />
            </span>
          )}
          <StatusBadge status={printer.overall_status} />
        </div>
      </div>

      {expanded && printer.tasks.length > 0 && (
        <div className="border-t border-[var(--brand-card-border)] divide-y divide-[var(--brand-card-border)]/50">
          {printer.tasks.map(task => {
            const due = [
                task.next_due_print_hours != null ? t('library.hours', { value: task.next_due_print_hours }) : null,
                task.next_due_date ? new Date(task.next_due_date).toLocaleDateString(formatLocale) : null,
            ].filter(Boolean).join(t('service.or'))
            return (
              <div key={task.task_id ?? 'default'} className={compact ? 'flex flex-col items-stretch gap-2 px-4 py-3' : 'flex items-center justify-between px-4 py-3'}>
                <div className="flex-1 min-w-0">
                  <div className="flex items-center gap-2">
                    <span className={`w-1.5 h-1.5 rounded-full shrink-0 ${STATUS_COLORS[task.status]?.dot || 'bg-[var(--brand-text-muted)]'}`} />
                    <span className="text-sm text-[var(--brand-text-primary)]">{task.task_name}</span>
                    {task.is_default && (
                      <span className="text-[10px] uppercase tracking-wide px-1.5 py-0.5 rounded-md bg-[var(--brand-input-bg)] text-[var(--brand-text-muted)]"
                        title={t('service.applies_until_a_maintenance_task_is')}>{t('service.default')}</span>
                    )}
                  </div>
                  <div className="flex flex-wrap items-center gap-x-4 gap-y-0.5 mt-1 ml-4">
                    {task.interval_print_hours != null && (
                      <PrinterNumber as="span" className="text-xs text-[var(--brand-text-muted)]">
                        <Clock size={10} className="inline mr-1" />{t('service.hours_since_service_h_display_interval', { hours_since_service: task.hours_since_service, display_interval_print_hours: task.display_interval_print_hours })}
                      </PrinterNumber>
                    )}
                    {task.interval_days != null && (
                      <span className="text-xs text-[var(--brand-text-muted)]">{t('service.days_since_service_d_interval_days', { days_since_service: task.days_since_service, interval_days: task.interval_days })}</span>
                    )}
                    {task.interval_print_count != null && (
                      <span className="text-xs text-[var(--brand-text-muted)]">
                        {task.prints_since_service == null ? t('service.unknown_every_count_prints_counting_starts', { count: task.interval_print_count }) : t('service.prints_since_service_count_prints', { prints_since_service: task.prints_since_service, count: task.interval_print_count })}
                      </span>
                    )}
                    {task.interval_filament_g != null && (
                      <span className="text-xs text-[var(--brand-text-muted)]">
                        {task.filament_g_since_service == null ? t('service.unknown_every_display_interval_filament_g', { display_interval_filament_g: task.display_interval_filament_g }) : t('service.display_filament_g_since_service_display', { display_filament_g_since_service: task.display_filament_g_since_service, display_interval_filament_g: task.display_interval_filament_g })}
                      </span>
                    )}
                    {task.due_detail && <span className="text-xs">{maintenanceLabel(task.status, t)} · {task.due_detail}</span>}
                    {(task.next_due_print_hours != null || task.next_due_date) && (
                      <PrinterNumber as="span" className="text-xs text-[var(--brand-text-muted)]" title={t('service.next_due_point_from_the_last')}>
                        {t('service.next_due_value', { value: due })}
                      </PrinterNumber>
                    )}
                    {task.last_serviced ? (
                      <span className="text-xs text-[var(--brand-text-muted)]">
                        {task.last_by ? t('service.last_time_by_last_by', { time: parseServerDate(task.last_serviced).toLocaleDateString(formatLocale), last_by: task.last_by }) : t('service.last_time', { time: parseServerDate(task.last_serviced).toLocaleDateString(formatLocale) })}
                      </span>
                    ) : (
                      <span className="text-xs text-[var(--brand-text-muted)] italic">{t('service.never_serviced')}</span>
                    )}
                  </div>
                  <div className="ml-4 mt-1.5 w-32">
                    <MaintenanceProgressBar percent={task.progress_percent} status={task.status} />
                  </div>
                </div>
                <Button
                  variant="secondary"
                  size="sm"
                  icon={CheckCircle}
                  className={compact ? 'min-h-11 self-start' : 'ml-3 shrink-0'}
                  onClick={e => { e.stopPropagation(); onLogMaintenance(printer, task) }}
                >
                  {t('service.log_service')}
                </Button>
              </div>
            )
          })}
          {/* Ad-hoc maintenance button */}
          <div className="px-4 py-2">
            <Button
              variant="ghost"
              size="sm"
              icon={Plus}
              onClick={() => onLogMaintenance(printer, null)}
            >
              {t('service.log_ad_hoc_maintenance')}
            </Button>
          </div>
        </div>
      )}

      {expanded && printer.tasks.length === 0 && (
        <div className="p-4 text-sm text-[var(--brand-text-muted)] text-center border-t border-[var(--brand-card-border)]">
          {t('service.no_maintenance_tasks_apply_to_this')}
        </div>
      )}
    </div>
  )
}

/* ======================== Main Page ======================== */

export default function Maintenance() {
  const { t, formatLocale } = useTranslation()
  const money = useMoney()
  const queryClient = useQueryClient()
  const [activeTab, setActiveTab] = useState('status')
  const [logModal, setLogModal] = useState(null)
  const [showTaskForm, setShowTaskForm] = useState(false)
  const [editingTask, setEditingTask] = useState(null)
  const [historyFilter, setHistoryFilter] = useState('')
  const [historyDateFrom, setHistoryDateFrom] = useState('')
  const [historyDateTo, setHistoryDateTo] = useState('')
  const [deleteTaskTarget, setDeleteTaskTarget] = useState(null)
  const [deleteLogTarget, setDeleteLogTarget] = useState(null)

  // ---- Queries ----
  const { data: statusData = [], isLoading: statusLoading } = useQuery({
    queryKey: ['maintenance', 'status'],
    queryFn: () => maintenance.getStatus(),
  })

  const { data: tasks = [] } = useQuery({
    queryKey: ['maintenance', 'tasks'],
    queryFn: () => maintenance.getTasks(),
  })

  const { data: logs = [] } = useQuery({
    queryKey: ['maintenance', 'logs', historyFilter],
    queryFn: () => maintenance.getLogs(historyFilter || null),
  })

  // ---- Mutations ----
  const invalidate = () => queryClient.invalidateQueries({ queryKey: ['maintenance'] })

  const logMutation = useMutation({
    mutationFn: (data: Parameters<typeof maintenance.createLog>[0]) => maintenance.createLog(data),
    onSuccess: () => { invalidate(); setLogModal(null) },
    onError: (err: Error) => toast.error(t('service.log_maintenance_failed_error', { error: requestMessage(err, t) || t('common.unknown_error') })),
  })

  const createTaskMutation = useMutation({
    mutationFn: (data: Parameters<typeof maintenance.createTask>[0]) => maintenance.createTask(data),
    onSuccess: () => { invalidate(); setShowTaskForm(false) },
    onError: (err: Error) => toast.error(t('service.create_task_failed_error', { error: requestMessage(err, t) || t('common.unknown_error') })),
  })

  const updateTaskMutation = useMutation({
    mutationFn: ({ id, data }: { id: number; data: Parameters<typeof maintenance.updateTask>[1] }) => maintenance.updateTask(id, data),
    onSuccess: () => { invalidate(); setEditingTask(null) },
    onError: (err: Error) => toast.error(t('service.update_task_failed_error', { error: requestMessage(err, t) || t('common.unknown_error') })),
  })

  const deleteTaskMutation = useMutation({
    mutationFn: (id: Parameters<typeof maintenance.deleteTask>[0]) => maintenance.deleteTask(id),
    onSuccess: invalidate,
    onError: (err: Error) => toast.error(t('service.delete_task_failed_error', { error: requestMessage(err, t) || t('common.unknown_error') })),
  })

  const deleteLogMutation = useMutation({
    mutationFn: (id: Parameters<typeof maintenance.deleteLog>[0]) => maintenance.deleteLog(id),
    onSuccess: invalidate,
    onError: (err: Error) => toast.error(t('service.delete_log_failed_error', { error: requestMessage(err, t) || t('common.unknown_error') })),
  })

  const seedMutation = useMutation({
    mutationFn: () => maintenance.seedDefaults(),
    onSuccess: invalidate,
    onError: (err: Error) => toast.error(t('service.seed_defaults_failed_error', { error: requestMessage(err, t) || t('common.unknown_error') })),
  })

  // ---- Stats ----
  const overdueCount = statusData.filter(p => p.overall_status === 'overdue').length
  const dueSoonCount = statusData.filter(p => p.overall_status === 'due_soon').length

  // Filter logs by date range
  const filteredLogs = logs.filter(log => {
    if (historyDateFrom && log.performed_at && log.performed_at.split('T')[0] < historyDateFrom) return false
    if (historyDateTo && log.performed_at && log.performed_at.split('T')[0] > historyDateTo) return false
    return true
  })

  const tabs = [
    { id: 'status', label: t('dashboard.fleet_status'), icon: Activity },
    { id: 'templates', label: t('service.task_templates'), icon: Settings },
    { id: 'history', label: t('maintenance.history'), icon: History },
  ]

  return (
    <div className="p-4 md:p-6 space-y-6">
      {/* Header */}
      <PageHeader icon={Wrench} title={t('nav.maintenance')}>
        {overdueCount > 0 && (
          <span className="bg-red-500/10 text-red-400 px-3 py-1 rounded-full text-sm flex items-center gap-1.5">
            <AlertCircle size={14} /> {t('service.count_overdue', { count: overdueCount })}
          </span>
        )}
        {dueSoonCount > 0 && (
          <span className="bg-yellow-500/10 text-yellow-400 px-3 py-1 rounded-full text-sm flex items-center gap-1.5">
            <AlertTriangle size={14} /> {t('service.count_due_soon', { count: dueSoonCount })}
          </span>
        )}
      </PageHeader>

      {/* Tabs */}
      <TabBar
        tabs={tabs.map(t => ({ value: t.id, label: t.label, icon: t.icon }))}
        active={activeTab}
        onChange={setActiveTab}
      />

      {/* ==================== Fleet Status Tab ==================== */}
      {activeTab === 'status' && (
        <div className="space-y-3">
          <p className="text-sm text-[var(--brand-text-secondary)]">{t('service.the_rate_counts_failed_and_stopped')}</p>
          {statusLoading && <PageState kind="loading" className="text-[var(--brand-text-muted)] text-center py-8">{t('service.loading_fleet_status')}</PageState>}

          {!statusLoading && statusData.length === 0 && (
            <EmptyState
              icon={Wrench}
              title={t('service.no_printers_found')}
              description={t('service.add_printers_first_then_seed_default')}
            />
          )}

          {!statusLoading && statusData.length > 0 && tasks.length === 0 && (
            <EmptyState
              icon={Settings}
              title={t('service.no_maintenance_tasks_configured_yet')}
            >
              <Button
                onClick={() => seedMutation.mutate()}
                loading={seedMutation.isPending}
              >
                {t('service.seed_default_maintenance_tasks')}
              </Button>
            </EmptyState>
          )}

          {statusData.map(printer => (
            <PrinterCard key={printer.printer_id} printer={printer}
              onLogMaintenance={(p, t) => setLogModal({ printer: p, task: t })} />
          ))}
        </div>
      )}

      {/* ==================== Task Templates Tab ==================== */}
      {activeTab === 'templates' && (
        <div className="space-y-4">
          <div className="flex justify-between items-center">
            <span className="text-sm text-[var(--brand-text-secondary)]">{t('service.count_task_templates', { count: tasks.length })}</span>
            <div className="flex gap-2">
              <Button
                variant="secondary"
                size="sm"
                onClick={() => seedMutation.mutate()}
                loading={seedMutation.isPending}
              >
                {t('service.seed_defaults')}
              </Button>
              <Button
                size="sm"
                icon={Plus}
                onClick={() => { setShowTaskForm(true); setEditingTask(null) }}
              >
                {t('service.add_task')}
              </Button>
            </div>
          </div>

          {showTaskForm && !editingTask && (
            <TaskForm printers={statusData} onSave={data => createTaskMutation.mutate(data)} onCancel={() => setShowTaskForm(false)}
              saving={createTaskMutation.isPending} />
          )}

          <div className="border border-[var(--brand-card-border)] rounded-md overflow-hidden overflow-x-auto">
            <Table className="w-full text-sm sm:min-w-[500px]">
              <thead>
                <tr className="bg-[var(--brand-card-bg)] text-[var(--brand-text-secondary)] text-xs uppercase">
                  <th className="text-left px-4 py-3">{t('service.task')}</th>
                  <th className="text-left px-4 py-3 hidden sm:table-cell">{t('service.applies_to')}</th>
                  <th className="text-right px-4 py-3">{t('service.service_interval')}</th>
                  <th className="text-right px-4 py-3 hidden sm:table-cell">{t('models.cost')}</th>
                  <th className="text-right px-4 py-3 w-20">{t('common.actions')}</th>
                </tr>
              </thead>
              <tbody>
                {tasks.map(task => (
                  editingTask?.id === task.id ? (
                    <tr key={task.id}>
                      <td colSpan={5} className="p-2">
                        <TaskForm printers={statusData} task={task}
                          onSave={data => updateTaskMutation.mutate({ id: task.id, data })}
                          onCancel={() => setEditingTask(null)}
                          saving={updateTaskMutation.isPending} />
                      </td>
                    </tr>
                  ) : (
                    <tr key={task.id} className="border-t border-[var(--brand-card-border)]/50 hover:bg-[var(--brand-input-bg)]/30">
                      <td className="px-4 py-3">
                        <div className="text-[var(--brand-text-primary)]">{task.name}</div>
                        <div className="sm:hidden text-xs text-[var(--brand-text-secondary)] break-words">{targetLabel(task, t)}</div>
                        {task.description && <div className="text-[var(--brand-text-muted)] text-xs mt-0.5 max-w-xs truncate">{task.description}</div>}
                      </td>
                      <td className="px-4 py-3 text-[var(--brand-text-secondary)] hidden sm:table-cell">{targetLabel(task, t)}</td>
                      <td className="px-4 py-3 text-right text-[var(--brand-text-secondary)]">{[
                        task.interval_print_hours != null && t('service.count_print_hours', { count: task.display_interval_print_hours }),
                        task.interval_days != null && t('service.count_days', { count: task.interval_days }),
                        task.interval_print_count != null && t('setupPrinter.count_prints', { count: task.interval_print_count }),
                        task.interval_filament_g != null && t('service.display_interval_filament_g_g_of', { display_interval_filament_g: task.display_interval_filament_g }),
                      ].filter(Boolean).join(t('service.or')) || '—'}</td>
                      <td className="px-4 py-3 text-right text-[var(--brand-text-secondary)] hidden sm:table-cell">{task.estimated_cost != null ? money(task.estimated_cost) : '—'}</td>
                      <td className="px-4 py-3 text-right">
                        <div className="flex items-center gap-1 justify-end">
                          <button aria-label={t('service.edit_task')} onClick={() => { setEditingTask(task); setShowTaskForm(false) }}
                            className="text-[var(--brand-text-muted)] hover:text-[var(--brand-text-primary)] p-1"><Edit2 size={14} /></button>
                          <button aria-label={t('service.delete_task')} onClick={() => setDeleteTaskTarget(task)}
                            className="text-[var(--brand-text-muted)] hover:text-red-400 p-1"><Trash2 size={14} /></button>
                        </div>
                      </td>
                    </tr>
                  )
                ))}
              </tbody>
            </Table>
            {tasks.length === 0 && (
              <div className="p-4">
                <EmptyState
                  icon={Settings}
                  title={t('service.no_task_templates_yet')}
                  description={t('service.click_seed_defaults_or_add_task')}
                />
              </div>
            )}
          </div>
        </div>
      )}

      {/* ==================== History Tab ==================== */}
      {activeTab === 'history' && (
        <div className="space-y-4">
          <div className="flex flex-wrap justify-between items-center gap-3">
            <div className="flex flex-wrap items-center gap-2">
              <select aria-label={t('service.filter_history_by_printer')} value={historyFilter} onChange={e => setHistoryFilter(e.target.value)}
                className="bg-[var(--brand-input-bg)] border border-[var(--brand-card-border)] rounded-md px-3 py-1.5 text-[var(--brand-text-primary)] text-sm">
                <option value="">{t('archive.all_printers')}</option>
                {statusData.map(p => <option key={p.printer_id} value={p.printer_id}>{p.printer_name}</option>)}
              </select>
              <div className="flex items-center gap-1.5">
                <Calendar size={14} className="text-[var(--brand-text-muted)]" />
                <input type="date" value={historyDateFrom} onChange={e => setHistoryDateFrom(e.target.value)}
                  className="bg-[var(--brand-input-bg)] border border-[var(--brand-card-border)] rounded-md px-2 py-1.5 text-[var(--brand-text-primary)] text-sm" />
                <span className="text-[var(--brand-text-muted)] text-xs">{t('service.to')}</span>
                <input type="date" value={historyDateTo} onChange={e => setHistoryDateTo(e.target.value)}
                  className="bg-[var(--brand-input-bg)] border border-[var(--brand-card-border)] rounded-md px-2 py-1.5 text-[var(--brand-text-primary)] text-sm" />
              </div>
            </div>
            <span className="text-sm text-[var(--brand-text-secondary)]">{t('service.count_records', { count: filteredLogs.length })}</span>
          </div>

          <div className="border border-[var(--brand-card-border)] rounded-md overflow-hidden overflow-x-auto">
            <Table className="w-full text-sm min-w-[500px]">
              <thead>
                <tr className="bg-[var(--brand-card-bg)] text-[var(--brand-text-secondary)] text-xs uppercase">
                  <th className="text-left px-4 py-3">{t('order.date')}</th>
                  <th className="text-left px-4 py-3">{t('common.printer')}</th>
                  <th className="text-left px-4 py-3">{t('service.task')}</th>
                  <th className="text-left px-4 py-3 hidden sm:table-cell">{t('service.by')}</th>
                  <th className="text-right px-4 py-3 hidden sm:table-cell">{t('models.cost')}</th>
                  <th className="text-right px-4 py-3 hidden sm:table-cell">{t('service.down')}</th>
                  <th className="text-right px-4 py-3">{t('service.hrs_svc')}</th>
                  <th className="w-10"></th>
                </tr>
              </thead>
              <tbody>
                {filteredLogs.map(log => {
                  const pName = statusData.find(p => p.printer_id === log.printer_id)?.printer_name || t('planner.printer_number', { printer_id: log.printer_id })
                  return (
                    <tr key={log.id} className="border-t border-[var(--brand-card-border)]/50 hover:bg-[var(--brand-input-bg)]/30">
                      <td className="px-4 py-3 text-[var(--brand-text-secondary)]">{log.performed_at ? parseServerDate(log.performed_at).toLocaleDateString(formatLocale) : '—'}</td>
                      <td className="px-4 py-3 text-[var(--brand-text-primary)]">{pName}</td>
                      <td className="px-4 py-3 text-[var(--brand-text-primary)]">
                        {log.task_name}
                        {log.notes && <div className="text-[var(--brand-text-muted)] text-xs mt-0.5 truncate max-w-xs">{log.notes}</div>}
                      </td>
                      <td className="px-4 py-3 text-[var(--brand-text-secondary)] hidden sm:table-cell">{log.performed_by || '—'}</td>
                      <td className="px-4 py-3 text-right text-[var(--brand-text-secondary)] hidden sm:table-cell">{log.cost != null ? money(log.cost) : '—'}</td>
                      <td className="px-4 py-3 text-right text-[var(--brand-text-secondary)] hidden sm:table-cell">{log.downtime_minutes ? t('service.value_m', { value: log.downtime_minutes }) : '—'}</td>
                      <td className="px-4 py-3 text-right text-[var(--brand-text-secondary)] font-mono text-xs">{t('library.hours', { value: log.print_hours_at_service })}</td>
                      <td className="px-4 py-2 text-right">
                        <button aria-label={t('service.delete_log_entry')} onClick={() => setDeleteLogTarget(log)}
                          className="text-[var(--brand-text-muted)] hover:text-red-400 p-1"><Trash2 size={13} /></button>
                      </td>
                    </tr>
                  )
                })}
              </tbody>
            </Table>
            {logs.length === 0 && (
              <div className="p-4">
                <EmptyState
                  icon={History}
                  title={t('service.no_maintenance_history_recorded_yet')}
                  description={t('service.log_service_from_the_fleet_status')}
                />
              </div>
            )}
          </div>
        </div>
      )}

      {/* Log Maintenance Modal */}
      {logModal && (
        <LogMaintenanceModal printer={logModal.printer} task={logModal.task}
          onClose={() => setLogModal(null)}
          onSave={data => logMutation.mutate(data)}
          saving={logMutation.isPending} />
      )}

      <ConfirmModal
        open={!!deleteTaskTarget}
        onConfirm={() => { deleteTaskMutation.mutate(deleteTaskTarget.id); setDeleteTaskTarget(null) }}
        onCancel={() => setDeleteTaskTarget(null)}
        title={t('service.delete_task_2')}
        message={deleteTaskTarget ? t('service.delete_name_this_cannot_be_undone', { name: deleteTaskTarget.name }) : ''}
        confirmText={t('common.delete')}
      />

      <ConfirmModal
        open={!!deleteLogTarget}
        onConfirm={() => { deleteLogMutation.mutate(deleteLogTarget.id); setDeleteLogTarget(null) }}
        onCancel={() => setDeleteLogTarget(null)}
        title={t('service.delete_log_entry_2')}
        message={t('service.delete_this_maintenance_log_entry_this')}
        confirmText={t('common.delete')}
      />
    </div>
  )
}
