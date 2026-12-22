import { useState } from 'react'
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import toast from 'react-hot-toast'
import { useLicense } from '../../LicenseContext'
import { printerAvailability, type AvailabilityValue } from '../../api/printerAvailability'
import { useTranslation } from '../../contexts/I18nContext'
import { useMediaQuery } from '../../hooks/useMediaQuery'
import { requestMessage } from '../../i18n/requestError'
import { localizedDays } from '../../utils/attendedHours'
import WeeklyHoursEditor from '../common/WeeklyHoursEditor'
import { Button, Card, Switch } from '../ui'

function groupedHours(weekly: AvailabilityValue['weekly'], locale: string) {
  const groups: { first: string; last: string; hours: string }[] = []
  for (const { key, label } of localizedDays(locale, 'short')) {
    const hours = weekly[key].map(window => window.join('-')).join(', ')
    const previous = groups[groups.length - 1]
    if (previous?.hours === hours) previous.last = label
    else groups.push({ first: label, last: label, hours })
  }
  return groups.filter(group => group.hours).map(({ first, last, hours }) =>
    `${first === last ? first : first + '-' + last} ${hours}`)
}

export default function AvailableHours({ printerId }: { printerId: number }) {
  const licensed = useLicense().hasFeature('printer_availability')
  const { t } = useTranslation()
  const phone = useMediaQuery('(max-width: 639px)')
  const client = useQueryClient()
  const admin = client.getQueryData<{ role: string }>(['auth', 'me'])?.role === 'admin'
  const headingId = `available-hours-${printerId}`
  const queryKey = ['printer-availability', printerId]
  const query = useQuery({ queryKey, queryFn: () => printerAvailability.get(printerId), enabled: licensed })
  const [draft, setDraft] = useState<AvailabilityValue | null>(null)
  const save = useMutation({
    mutationFn: (value: AvailabilityValue) => printerAvailability.put(printerId, value),
    retry: false,
    onSuccess: result => {
      client.setQueryData(queryKey, result)
      setDraft(null)
      toast.success(t('general.saved'))
      for (const key of [['printer', String(printerId)], ['printers'], ['timeline'], ['next-suggestion', printerId], ['jobs'], ['job']]) {
        void client.invalidateQueries({ queryKey: key })
      }
    },
  })

  if (!licensed || query.data?.licensed === false) return null
  const stored = query.data
  const form = draft ?? stored
  const edit = (changes: Partial<AvailabilityValue>) => {
    if (save.isError) save.reset()
    setDraft({ ...form, ...changes })
  }
  return <Card className="my-4 min-w-0 space-y-3 break-words text-sm">
    <h2 id={headingId} className="font-display text-lg font-semibold">{t('availability.title')}</h2>
    {query.isError && <p role="alert">{requestMessage(query.error, t)} <Button onClick={() => query.refetch()}>{t('common.retry')}</Button></p>}
    {query.isLoading && <p role="status">{t('common.loading')}</p>}
    {stored && <>
      <p className="text-[var(--brand-text-secondary)]">{t('availability.zone', { zone: stored.timezone })}</p>
      {admin && !phone ? (
        <fieldset aria-labelledby={headingId} disabled={save.isPending} className="min-w-0 space-y-3">
          <Switch role="switch" label={t('availability.limit')} checked={form.enabled}
            onChange={event => edit({ enabled: event.target.checked })} />
          <WeeklyHoursEditor idPrefix={`available-${printerId}`} value={form.weekly} disabled={!form.enabled}
            emptyLabel={t('availability.empty')} onChange={days => edit({ weekly: { ...form.weekly, ...days } })} />
          <label className="flex items-center gap-2">
            <input type="checkbox" checked={form.runs_past_end} disabled={!form.enabled}
              onChange={event => edit({ runs_past_end: event.target.checked })} />
            {t('availability.allow_overrun')}
          </label>
          <p className="text-[var(--brand-text-secondary)]">{t('availability.help')}</p>
          {save.isError && <p role="alert">{requestMessage(save.error, t)}</p>}
          <Button type="button" loading={save.isPending} onClick={() => save.mutate({
            enabled: form.enabled, runs_past_end: form.runs_past_end, weekly: form.weekly,
          })}>{t('common.save')}</Button>
        </fieldset>
      ) : <>
        {stored.enabled ? <>
          <ul>{groupedHours(stored.weekly, t.locale).map(line => <li key={line}>{line}</li>)}</ul>
          {stored.runs_past_end && <p>{t('availability.overrun')}</p>}
        </> : <p>{t('availability.always')}</p>}
        {admin && phone && <p>{t('availability.computer')}</p>}
      </>}
    </>}
  </Card>
}
