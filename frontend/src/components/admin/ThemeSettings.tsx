import { useTranslation } from '../../contexts/I18nContext'
import ThemePicker from '../layout/ThemePicker'

export default function ThemeSettings() {
  const { t } = useTranslation()
  return <section aria-labelledby="settings-theme" className="bg-[var(--brand-card-bg)] rounded-md border border-[var(--brand-card-border)] p-4 md:p-6 mb-4 md:mb-6">
    <h2 id="settings-theme" className="text-lg font-semibold mb-2">{t('accessStatus.theme')}</h2>
    <p className="text-sm text-[var(--brand-text-secondary)] mb-4">{t('accessStatus.theme_family_and_density_are_saved_on')}</p>
    <div className="max-w-sm space-y-3"><ThemePicker /></div>
  </section>
}
