import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { useState } from 'react'
import { fetchAPI } from '../../api/client'
import { useTranslation } from '../../contexts/I18nContext'
import { useLicense } from '../../LicenseContext'
import { Button, Card, Input } from '../ui'

type InvoiceTax = { label: string; rate_percent: number | null }
const endpoint = '/orders/invoice-tax'
const queryKey = ['invoice-tax']

export default function InvoiceTaxSetting() {
  const { t } = useTranslation()
  const lic = useLicense()
  const cache = useQueryClient()
  const { data, error } = useQuery({ queryKey, queryFn: () => fetchAPI<InvoiceTax>(endpoint) })
  const [draft, setDraft] = useState<{ label: string; rate: string } | null>(null)
  const save = useMutation({
    mutationFn: (setting: InvoiceTax) => fetchAPI<InvoiceTax>(endpoint, {
      method: 'PUT', body: JSON.stringify(setting),
    }),
    onSuccess: setting => {
      cache.setQueryData(queryKey, setting)
      setDraft(null)
    },
  })

  // A saved tax still prints on existing invoices after a downgrade.
  // No data (loading, or a failed first read) counts as no saved tax; a failed re-read keeps the card.
  if (!lic.hasFeature('orders') && data?.rate_percent == null) return null

  const label = draft?.label ?? data?.label ?? ''
  const rate = draft?.rate ?? String(data?.rate_percent ?? '')
  const unchanged = label.trim() === data?.label && Number(rate) === data?.rate_percent

  return <Card padding="lg">
    <h3 className="font-semibold">{t('farmConfig.invoice_tax')}</h3>
    <p className="my-2 text-sm">{t('farmConfig.invoice_tax_help')}</p>
    {error ? <p role="alert">{error.message}</p> : !data ? <p role="status">{t('common.loading')}</p> :
      <form onSubmit={event => {
        event.preventDefault()
        save.mutate({ label: label.trim(), rate_percent: Number(rate) })
      }}>
        <div className="grid gap-3 sm:grid-cols-2">
          <Input label={t('farmConfig.tax_name')} placeholder={t('farmConfig.tax_name_example')}
            value={label} required disabled={save.isPending}
            onChange={event => setDraft({ label: event.target.value, rate })} />
          <Input label={t('farmConfig.tax_rate')} type="number" min="0.001" max="50" step="0.001"
            value={rate} required disabled={save.isPending}
            onChange={event => setDraft({ label, rate: event.target.value })} />
        </div>
        <div className="mt-3 flex flex-wrap items-center gap-2">
          <Button type="submit" disabled={save.isPending || !label.trim() || !rate || unchanged}>{t('common.save')}</Button>
          <Button type="button" variant="secondary" disabled={save.isPending || data.rate_percent === null}
            onClick={() => save.mutate({ label: '', rate_percent: null })}>{t('common.remove')}</Button>
          {save.isSuccess && !draft && <span role="status">{t('general.settings_saved')}</span>}
        </div>
        {save.isError && <p role="alert">{save.error.message}</p>}
      </form>}
  </Card>
}
