import { useTranslation } from '../../contexts/I18nContext'
import type { Translate } from '../../i18n/translate'
import { detectionLabel } from './visionLabels'
import { useQuery } from '@tanstack/react-query'
import { Eye, AlertTriangle } from 'lucide-react'
import { vision, type VisionDetectionListParams } from '../../api'
import { useNavigate } from 'react-router-dom'

const TYPE_META = {
  spaghetti: { color: 'text-red-400' },
  first_layer: { color: 'text-amber-400' },
  detachment: { color: 'text-orange-400' },
}

function timeAgo(dateStr: string, t: Translate) {
  if (!dateStr) return ''
  const now = Date.now()
  const d = new Date(dateStr + (dateStr.includes('Z') ? '' : 'Z')).getTime()
  const diff = Math.floor((now - d) / 1000)
  if (diff < 60) return t('age.now')
  if (diff < 3600) return t('vis.minutes', { count: Math.floor(diff / 60) })
  if (diff < 86400) return t('vis.hours', { count: Math.floor(diff / 3600) })
  return t('vis.days', { count: Math.floor(diff / 86400) })
}

/**
 * Compact detection feed for embedding in Dashboard or printer detail pages.
 * Props:
 *   printerId - optional, filter to one printer
 *   limit - number of items (default 5)
 */
export default function DetectionFeed({ printerId, limit = 5 }: { printerId?: number; limit?: number }) {
  const { t } = useTranslation()
  const navigate = useNavigate()
  const params: VisionDetectionListParams = { limit, status: 'pending' }
  if (printerId) params.printer_id = printerId

  const { data } = useQuery({
    queryKey: ['vision-detections-feed', printerId],
    queryFn: () => vision.getDetections(params),
    refetchInterval: 15000,
  })

  const items = data?.items || []
  if (items.length === 0) return null

  return (
    <div className="bg-[var(--brand-bg)] rounded-md border border-[var(--brand-card-border)] p-3">
      <div className="flex items-center justify-between mb-2">
        <h3 className="text-sm font-medium flex items-center gap-1.5">
          <Eye size={14} className="text-amber-400" />
          {t('vis.active_detections')}
        </h3>
        <button
          onClick={() => navigate('/detections')}
          className="text-xs text-[var(--brand-text-muted)] hover:text-white transition-colors"
        >
          {t('vis.view_all')}
        </button>
      </div>
      <div className="space-y-1.5">
        {items.map(det => (
          <div
            key={det.id}
            className="flex items-center gap-2 py-1.5 px-2 rounded-md bg-[var(--brand-card-bg)] hover:bg-[var(--brand-surface)] cursor-pointer transition-colors"
            onClick={() => navigate('/detections')}
          >
            <AlertTriangle size={12} className={TYPE_META[det.detection_type]?.color || 'text-[var(--brand-text-muted)]'} />
            <span className={`text-xs font-medium ${TYPE_META[det.detection_type]?.color}`}>
              {detectionLabel(det.detection_type, t)}
            </span>
            {!printerId && (
              <span className="text-xs text-[var(--brand-text-muted)] truncate">
                {det.printer_nickname || det.printer_name}
              </span>
            )}
            <span className="text-xs font-mono text-[var(--brand-text-muted)] ml-auto">
              {(det.confidence * 100).toFixed(0)}%
            </span>
            <span className="text-[10px] text-[var(--brand-text-muted)]">
              {timeAgo(det.created_at, t)}
            </span>
          </div>
        ))}
      </div>
    </div>
  )
}
