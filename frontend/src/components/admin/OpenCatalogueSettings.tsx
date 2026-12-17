import { useTranslation } from '../../contexts/I18nContext'
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { openCatalogue } from '../../api/inventory'
import { Button } from '../ui'

export default function OpenCatalogueSettings() {
  const { t } = useTranslation()
  const client = useQueryClient()
  const status = useQuery({ queryKey: ['open-catalogue'], queryFn: openCatalogue.status })
  const change = useMutation({
    mutationFn: (action: File | 'download' | 'remove') => {
      if (action === 'download') return openCatalogue.download()
      if (action === 'remove') return openCatalogue.remove()
      if (action.size > 16 * 1024 * 1024) throw new Error(t('openCatalogue.choose_a_catalogue_file_of_16_mb'))
      return openCatalogue.upload(action)
    },
    onSuccess: () => client.invalidateQueries({ queryKey: ['open-catalogue'] }),
  })
  const header = status.data
  return <section className="min-w-0 space-y-3 border-t border-[var(--brand-card-border)] pt-4">
    <h2 className="text-lg font-semibold">{t('openCatalogue.open_filament_catalogue')}</h2>
    <p>{t('openCatalogue.spoolmandb_mit_licence')}</p>
    {header && <p aria-live="polite">{header.loaded === true
      ? t('openCatalogue.entries_source', {
          entries: t('filamentCatalogue.count_entry_count_entries', { count: header.entry_count }),
          source: header.source === 'upload'
            ? t('openCatalogue.uploaded_time', { time: new Date(header.loaded_at).toLocaleString(t.locale === 'en' ? undefined : t.locale) })
            : t('openCatalogue.downloaded_time', { time: new Date(header.loaded_at).toLocaleString(t.locale === 'en' ? undefined : t.locale) }),
        })
      : header.corrupt ? t('openCatalogue.the_stored_catalogue_could_not_be_read') : t('openCatalogue.no_catalogue_loaded')}</p>}
    <label className="block">{t('openCatalogue.upload_filaments_json')}
      <input type="file" accept=".json,application/json" disabled={change.isPending}
        className="block min-h-11 w-full min-w-0 file:min-h-11"
        onChange={e => {
          const file = e.target.files?.[0]
          e.target.value = ''
          if (file) change.mutate(file)
        }} />
    </label>
    {header?.download_allowed && <div>
      <Button className="min-h-11" disabled={change.isPending} onClick={() => change.mutate('download')}>{t('openCatalogue.download_from_spoolmandb')}</Button>
      <p>{t('openCatalogue.contacts_donkie_github_io_once_nothing_about')}</p>
    </div>}
    {header?.loaded && <Button className="min-h-11" disabled={change.isPending} onClick={() => change.mutate('remove')}>{t('common.remove')}</Button>}
    {change.isPending && <p role="status">{t('openCatalogue.updating_catalogue')}</p>}
    {(change.error || status.error) && <p role="alert">{(change.error || status.error)?.message}</p>}
  </section>
}
