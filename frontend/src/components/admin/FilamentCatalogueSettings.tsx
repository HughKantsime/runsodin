import { useTranslation } from '../../contexts/I18nContext'
import OpenCatalogueSettings from './OpenCatalogueSettings'
import { useState } from 'react'
import { useMutation, useQueryClient } from '@tanstack/react-query'
import { filaments } from '../../api/inventory'
import { getCurrentUser } from '../../permissions'
import { Button } from '../ui'

export default function FilamentCatalogueSettings() {
  const { t } = useTranslation()
  const principal = getCurrentUser()
  const client = useQueryClient()
  const [file, setFile] = useState<File | null>(null)
  const [error, setError] = useState('')
  const mutation = useMutation({ mutationFn: filaments.importBambu, onSuccess: () => {
    client.invalidateQueries({ queryKey: ['filaments'] })
    client.invalidateQueries({ queryKey: ['printers'] })
    client.invalidateQueries({ queryKey: ['spools'] })
  } })
  if (principal?.role !== 'admin' || principal?.group_id) return <p>{t('filamentCatalogue.ask_an_installation_administrator_to_import_the')}</p>
  return <section className="max-w-2xl min-w-0 space-y-4">
    <h2 className="text-lg font-semibold">{t('filamentCatalogue.import_bambu_catalogue')}</h2>
    <p>{t('filamentCatalogue.choose_the_file_filaments_color_codes_json')}</p>
    <p>{t('filamentCatalogue.the_catalogue_is_shared_by_all_organisations')}</p>
    <label className="block">{t('filamentCatalogue.catalogue_file')}
      <input type="file" accept=".json,application/json" className="block w-full min-w-0 min-h-11 mt-1 text-sm text-[var(--brand-text-secondary)] file:min-h-11 file:mr-3 file:px-4 file:rounded-md file:border file:border-[var(--brand-card-border)] file:bg-[var(--brand-input-bg)] file:text-[var(--brand-text-secondary)] file:cursor-pointer" onChange={e => { setFile(e.target.files?.[0] || null); setError(''); mutation.reset() }} />
    </label>
    <Button className="min-h-11" disabled={!file || mutation.isPending} onClick={() => {
      if (!file) return
      if (file.size > 1024 * 1024) { setError(t('filamentCatalogue.choose_a_catalogue_file_smaller_than_1')); return }
      setError(''); mutation.mutate(file)
    }}>{mutation.isPending ? t('library.importing') : t('filamentCatalogue.import_bambu_catalogue')}</Button>
    {(error || mutation.error) && <p role="alert">{error || mutation.error?.message}</p>}
    {mutation.data && <div role="status" className="break-words">
      <p>{t('filamentCatalogue.created_added_updated_updated', { created: t('filamentCatalogue.count_entry_count_entries', { count: mutation.data.created }), updated: t('filamentCatalogue.count_entry_count_entries', { count: mutation.data.updated }) })}</p>
      {!!mutation.data.skipped?.length && <p>{t('filamentCatalogue.skipped_because_the_material_type_changed_codes', { codes: mutation.data.skipped.map(entry => entry.catalogue_code).join(', ') })}</p>}
      {mutation.data.preserved > (mutation.data.skipped?.length || 0) && <p>{t('filamentCatalogue.existing_material_types_were_kept_for_count', { count: mutation.data.preserved - (mutation.data.skipped?.length || 0) })}</p>}
      {mutation.data.unrecognised_types.length > 0 && <p>{t('filamentCatalogue.these_types_can_be_displayed_but_cannot', { types: mutation.data.unrecognised_types.join(', ') })}</p>}
    </div>}
    <OpenCatalogueSettings />
  </section>
}
