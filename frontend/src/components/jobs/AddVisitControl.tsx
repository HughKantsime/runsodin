import { useTranslation } from '../../contexts/I18nContext'
import { useFarmConfig } from '../../hooks/useFarmConfig'
import { useState } from 'react'
import { useMutation, useQueryClient } from '@tanstack/react-query'
import { CalendarPlus, X } from 'lucide-react'
import toast from 'react-hot-toast'
import { config as configApi } from '../../api'
import { getCurrentUser } from '../../permissions'
import { farmWindow } from '../../utils/farmTime'

/** Timeline header quick action: add a one-off attended visit (start, end). */
export default function AddVisitControl({ foundry = false }: { foundry?: boolean }) {
  const { t } = useTranslation()
  const principal = getCurrentUser()
  const canEdit = principal?.role === 'admin' && principal?.group_id == null
  const queryClient = useQueryClient()
  const [open, setOpen] = useState(false)
  const [start, setStart] = useState('')
  const [end, setEnd] = useState('')
  const [error, setError] = useState('')

  const { data: configData, isError, refetch } = useFarmConfig(canEdit)

  const saveVisit = useMutation({
    mutationFn: (entry: { start: string; end: string }) => configApi.addException('visits', entry),
    onSuccess: () => {
      queryClient.invalidateQueries({ queryKey: ['config'] })
      queryClient.invalidateQueries({ queryKey: ['timeline'] })
      queryClient.invalidateQueries({ queryKey: ['jobs'] })
      toast.success(t('jobTime.visit_added'))
      setStart('')
      setEnd('')
      setError('')
      setOpen(false)
    },
    onError: (err: any) => {
      const msg = err?.message || t('jobTime.could_not_add_visit')
      setError(msg)
      toast.error(msg)
    },
  })

  if (!canEdit) return null

  const zone = configData?.farm_timezone_effective?.zone
  const handleSubmit = (e: React.FormEvent) => {
    e.preventDefault()
    if (!start || !end) {
      setError(t('jobTime.choose_both_a_start_and'))
      return
    }
    try {
      saveVisit.mutate(farmWindow(start, end, zone, t))
      setError('')
    } catch (err) {
      setError((err as Error).message)
    }
  }

  return (
    <div className="relative inline-block">
      <button
        type="button"
        onClick={() => setOpen(v => !v)}
        aria-expanded={open}
        className={
          foundry
            ? 'f-button inline-flex items-center gap-1.5'
            : 'px-3 py-1.5 md:py-2 bg-[var(--brand-input-bg)] hover:bg-[var(--brand-card-border)] rounded-md inline-flex items-center gap-1.5 text-sm'
        }
      >
        <CalendarPlus size={14} /> {t('jobTime.add_a_visit')}
      </button>

      {open && (
        <form
          onSubmit={handleSubmit}
          aria-label={t('jobTime.add_a_one_off_visit')}
          className="absolute right-0 mt-2 z-40 w-72 max-w-[90vw] rounded-md border border-[var(--brand-card-border)] bg-[var(--brand-card-bg)] p-3 shadow-lg space-y-2.5"
        >
          <div className="flex items-center justify-between">
            <span className="text-sm font-medium">{t('jobTime.add_a_visit')}</span>
            <button type="button" aria-label={t('common.close')} onClick={() => setOpen(false)} className="p-1 text-[var(--brand-text-muted)] hover:text-[var(--brand-text-primary)]">
              <X size={14} />
            </button>
          </div>
          <div>
            <label htmlFor="quick-visit-start" className="block text-xs text-[var(--brand-text-secondary)] mb-1">{t('jobTime.start')} {zone && `(${zone})`}</label>
            <input
              id="quick-visit-start"
              type="datetime-local"
              value={start}
              onChange={e => setStart(e.target.value)}
              className="w-full bg-[var(--brand-input-bg)] text-[var(--brand-text-primary)] border border-[var(--brand-card-border)] rounded px-2 py-1.5 text-xs"
            />
          </div>
          <div>
            <label htmlFor="quick-visit-end" className="block text-xs text-[var(--brand-text-secondary)] mb-1">{t('jobTime.end')} {zone && `(${zone})`}</label>
            <input
              id="quick-visit-end"
              type="datetime-local"
              value={end}
              onChange={e => setEnd(e.target.value)}
              className="w-full bg-[var(--brand-input-bg)] text-[var(--brand-text-primary)] border border-[var(--brand-card-border)] rounded px-2 py-1.5 text-xs"
            />
          </div>
          {isError && <p role="alert">{t('jobTime.zone_error')} <button type="button" onClick={() => refetch()}>{t('common.retry')}</button></p>}
          {error && <p role="alert" className="text-xs text-red-400">{error}</p>}
          <div className="flex items-center justify-end gap-2">
            <button
              type="button"
              onClick={() => setOpen(false)}
              className="px-2.5 py-1 text-xs rounded border border-[var(--brand-card-border)] text-[var(--brand-text-secondary)]"
            >
              {t('common.cancel')}
            </button>
            <button
              type="submit"
              disabled={!zone || isError || saveVisit.isPending}
              className="px-3 py-1 text-xs font-medium rounded bg-[var(--brand-primary)] text-[var(--brand-content-bg)] disabled:opacity-60"
            >
              {saveVisit.isPending ? t('jobForm.saving') : t('jobTime.save_visit')}
            </button>
          </div>
        </form>
      )}
    </div>
  )
}
