import { useTranslation } from '../../contexts/I18nContext'
import { useMutation, useQueryClient } from '@tanstack/react-query'
import { useState } from 'react'
import { fetchAPI } from '../../api/client'
import { Button, Card } from '../ui'
import minorUnits from '../../utils/currencyMinorUnits.json'

export default function DisplayCurrencySetting({ saved, global, basis }: {
  saved: string | null; global: boolean; basis: 'organization' | 'global' | null
}) {
  const { t } = useTranslation()
  const [chosen, setChosen] = useState(saved ?? '')
  const cache = useQueryClient()
  const save = useMutation({
    mutationFn: () => fetchAPI('/orders/finance-settings' + (global ? '?global_scope=true' : ''), {
      method: 'PUT', body: JSON.stringify({ currency: chosen || null }),
    }),
    onSuccess: () => cache.invalidateQueries({ queryKey: ['config'] }),
  })
  return <Card padding="lg">
    <label className="block font-semibold">{t('farmConfig.display_currency')}
      <select className="ml-3" value={chosen} onChange={e => setChosen(e.target.value)}>
        <option value="">{t('farmConfig.not_set')}</option>
        {Object.keys(minorUnits).map(code => <option key={code}>{code}</option>)}
      </select>
    </label>
    <p className="my-2 text-sm">{basis === 'organization' ? t('farmConfig.set_by_your_organization') :
      basis === 'global' ? t('farmConfig.set_for_the_installation') : t('farmConfig.no_display_currency_is_set')}</p>
    <p className="my-2 text-sm">{t('farmConfig.this_currency_labels_amounts_without_converting_them')}</p>
    <Button onClick={() => save.mutate()} disabled={save.isPending || chosen === (saved ?? '')}>{t('farmConfig.save_currency')}</Button>
    {save.isError && <p role="alert">{save.error.message}</p>}
  </Card>
}
