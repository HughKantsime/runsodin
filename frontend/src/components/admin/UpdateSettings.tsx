import { useTranslation } from '../../contexts/I18nContext'
import type { Translate } from '../../i18n/translate'
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { updates, type UpdateStatus } from '../../api/system'
import { useOrg } from '../../contexts/OrgContext'
import Card from '../ui/Card'
import Button from '../ui/Button'

function lastResult(status: UpdateStatus, t: Translate) {
  if (status.outcome === 'unknown_installed_version') return t('update.odin_could_not_determine_the_installed_version')
  if (!status.checked_at) return t('update.no_check_yet')
  const date = new Date(status.checked_at).toLocaleString(t.locale === 'en' ? undefined : t.locale)
  if (status.outcome === 'too_large' || status.outcome === 'invalid_response') {
    return t('update.github_s_answer_could_not_be_read', { date })
  }
  if (status.outcome !== 'ok') return t('update.could_not_reach_github_on_date', { date })
  if (!status.newest) return t('update.no_released_versions_found')
  if (!status.available) return t('update.up_to_date')
  return status.security ? t('update.version_version_is_available_and_fixes_a', { version: status.newest }) : t('update.version_version_is_available', { version: status.newest })
}

export default function UpdateSettings() {
  const { t } = useTranslation()
  const disclosure = t('update.when_this_is_on_odin_asks_github')
  const { isAdmin } = useOrg()
  const client = useQueryClient()
  const queryKey = ['system-updates']
  const { data, isError } = useQuery({ queryKey, queryFn: updates.get, enabled: isAdmin, refetchInterval: 60000 })
  const change = useMutation({
    mutationFn: (action: boolean | 'check') => action === 'check' ? updates.check() : updates.configure(action),
    onSuccess: (status) => {
      client.setQueryData(queryKey, status)
      client.invalidateQueries({ queryKey: ['system-notices'] })
    },
  })
  if (!isAdmin) return null
  return (
    <Card padding="lg" className="mb-4 md:mb-6">
      <h2 className="text-lg font-display font-semibold mb-2">{t('update.updates')}</h2>
      <label className="flex items-center gap-2">
        <input type="checkbox" role="switch" checked={data?.enabled ?? false}
          disabled={!data || !!data.disabled_reason || change.isPending}
          onChange={event => change.mutate(event.target.checked)} />
        {t('update.check_for_new_odin_versions')}
      </label>
      <p className="text-sm mt-2">{disclosure}</p>
      {data?.disabled_reason && <p className="text-sm mt-2">{data.disabled_reason}</p>}
      {isError && <p role="alert">{t('update.could_not_load_update_settings')}</p>}
      {change.isError && <p role="alert">{change.error.message}</p>}
      {data && (data.enabled ? (
        <div className="text-sm space-y-2 mt-3">
          <p>{t('update.installed_version_value', { value: data.installed })}</p>
          <p>{t('update.newest_released_version_value', { value: data.newest ?? t('common.unknown') })}</p>
          {data.published_at && <p>{t('update.released_value', { value: new Date(data.published_at).toLocaleDateString(t.locale === 'en' ? undefined : t.locale) })}</p>}
          <p>{t('update.last_checked_value', { value: data.checked_at ? new Date(data.checked_at).toLocaleString(t.locale === 'en' ? undefined : t.locale) : t('serial.never') })}</p>
          <p role="status">{lastResult(data, t)}</p>
          <Button variant="secondary" disabled={change.isPending} onClick={() => change.mutate('check')}>{t('update.check_now')}</Button>
        </div>
      ) : data.disabled_reason && data.stored_enabled ? (
        <div className="text-sm space-y-2 mt-2">
          <p>{t('update.update_checks_were_switched_on_earlier_and')}</p>
          <Button variant="secondary" disabled={change.isPending} onClick={() => change.mutate(false)}>{t('update.turn_off')}</Button>
        </div>
      ) : (
        <p className="text-sm mt-2">{t('update.off_odin_does_not_check_for_updates')}</p>
      ))}
    </Card>
  )
}
