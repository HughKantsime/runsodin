import { Link } from 'react-router-dom'
import { useTranslation } from '../../contexts/I18nContext'
import { renderNamed } from '../../i18n/renderNamed'
import type { Job } from '../../types'

export default function JobNameMatch({ match }: { match: Job['name_match'] }) {
  const { t } = useTranslation()
  if (!match) return null
  return (
    <p className="text-sm text-[var(--brand-text-secondary)] [overflow-wrap:anywhere]">
      {renderNamed(t('jobs.name_match'), {
        file: match.model_id == null ? match.file_name :
          <Link className="underline" to={`/models?model=${match.model_id}`}>{match.file_name}</Link>,
      })}
    </p>
  )
}
