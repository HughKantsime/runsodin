import type { Translate } from '../../i18n/translate'
import { useTranslation } from '../../contexts/I18nContext'
import { alertMessage, alertTitle } from '../../utils/alertMessage'
import PageState from '../ui/PageState'
import { useState, useEffect, useRef } from 'react'
import { useNavigate } from 'react-router-dom'
import { alertTypeIcons } from './alertTypeIcons'
import { Bell } from 'lucide-react'
import toast from 'react-hot-toast'
import { alerts as alertsApi } from '../../api'
import { parseServerDate } from '../../utils/shared'

const SEVERITY_STYLES = {
  critical: { dot: 'bg-red-500', text: 'text-red-400' },
  warning: { dot: 'bg-amber-500', text: 'text-amber-400' },
  info: { dot: 'bg-green-500', text: 'text-green-400' },
}

function timeAgo(dateStr: string, t: Translate) {
  const now = new Date()
  const date = parseServerDate(dateStr)
  const seconds = Math.floor((now - date) / 1000)
  if (seconds < 60) return t('age.now')
  const minutes = Math.floor(seconds / 60)
  if (minutes < 60) return t.locale === 'en' ? `${minutes}m ago` : t('age.minutes', { count: minutes })
  const hours = Math.floor(minutes / 60)
  if (hours < 24) return t.locale === 'en' ? `${hours}h ago` : t('age.hours', { count: hours })
  const days = Math.floor(hours / 24)
  return t.locale === 'en' ? `${days}d ago` : t('age.days', { count: days })
}

export default function AlertBell() {
  const { t, formatLocale } = useTranslation()
  const [unreadCount, setUnreadCount] = useState(0)
  const [recentAlerts, setRecentAlerts] = useState([])
  const [isOpen, setIsOpen] = useState(false)
  const [loading, setLoading] = useState(false)
  const dropdownRef = useRef(null)
  const navigate = useNavigate()

  useEffect(() => {
    let generation = 0
    let mounted = true
    const fetchCount = async () => {
      const requestGeneration = ++generation
      try {
        const data = await alertsApi.unreadCount()
        if (mounted && requestGeneration === generation) setUnreadCount(data.unread_count)
      } catch (err: any) {
        console.error('Failed to fetch alert count:', err)
      }
    }
    fetchCount()
    const interval = setInterval(fetchCount, 10000)
    window.addEventListener('odin:alerts-changed', fetchCount)
    return () => {
      mounted = false
      clearInterval(interval)
      window.removeEventListener('odin:alerts-changed', fetchCount)
    }
  }, [])

  useEffect(() => {
    if (isOpen) {
      setLoading(true)
      alertsApi.list({ limit: 10 })
        .then(data => setRecentAlerts(data))
        .catch(err => console.error('Failed to fetch alerts:', err))
        .finally(() => setLoading(false))
    }
  }, [isOpen])

  useEffect(() => {
    const handleClickOutside = (e) => {
      if (dropdownRef.current && !dropdownRef.current.contains(e.target)) {
        setIsOpen(false)
      }
    }
    if (isOpen) document.addEventListener('mousedown', handleClickOutside)
    return () => document.removeEventListener('mousedown', handleClickOutside)
  }, [isOpen])

  const handleAlertClick = async (alert) => {
    try {
      if (!alert.is_read) {
        await alertsApi.markRead(alert.id)
        setUnreadCount(prev => Math.max(0, prev - 1))
        setRecentAlerts(prev => prev.map(a => a.id === alert.id ? { ...a, is_read: true } : a))
      }
    } catch (err: any) {
      toast.error(t('alerts.read_failed'))
    }
    setIsOpen(false)
    if (alert.job_id) navigate('/jobs')
    else if (alert.metadata_json?.kind === 'demand_short') navigate('/spools?view=demand')
    else if (alert.spool_id) navigate('/spools')
    else if (alert.printer_id) navigate('/printers')
    else navigate('/alerts')
  }

  const handleMarkAllRead = async () => {
    try {
      await alertsApi.markAllRead()
      setUnreadCount(0)
      setRecentAlerts(prev => prev.map(a => ({ ...a, is_read: true })))
    } catch (err: any) {
      toast.error(t('frame.read_failed'))
    }
  }

  return (
    <div className="relative" ref={dropdownRef}>
      <button
        onClick={() => setIsOpen(!isOpen)}
        className="relative p-2 rounded-md transition-colors hover:bg-[var(--brand-surface)] max-sm:min-h-11 max-sm:min-w-11 max-sm:flex max-sm:items-center max-sm:justify-center"
        style={{ color: 'var(--brand-text-secondary)' }}
        aria-label={unreadCount > 0 ? t('frame.unread', { count: unreadCount }) : t('settings.notifications')}
        aria-expanded={isOpen}
        aria-haspopup="true"
      >
        <Bell size={20} aria-hidden="true" />
        {unreadCount > 0 && (
          <span className="alert-count absolute -top-0.5 -right-0.5 min-w-[18px] h-[18px] flex items-center justify-center bg-red-500 text-white text-[10px] font-bold rounded-full px-1" aria-hidden="true">
            {unreadCount > 99 ? '99+' : unreadCount}
          </span>
        )}
      </button>

      {isOpen && (
        <div
          className="absolute right-0 top-full mt-2 w-80 rounded-md border shadow-xl z-50 overflow-hidden"
          style={{
            backgroundColor: 'var(--brand-card-bg)',
            borderColor: 'var(--brand-sidebar-border)',
          }}
        >
          <div className="flex items-center justify-between px-4 py-3" style={{ borderBottom: '1px solid var(--brand-sidebar-border)' }}>
            <span className="text-sm font-semibold" style={{ color: 'var(--brand-text-primary)' }}>{t('settings.notifications')}</span>
            {unreadCount > 0 && (
              <button
                onClick={handleMarkAllRead}
                className="text-xs transition-colors"
                style={{ color: 'var(--brand-accent)' }}
              >
                {t('alerts.read_all')}
              </button>
            )}
          </div>

          <div className="max-h-80 overflow-y-auto">
            {loading ? (
              <PageState kind="loading" className="p-4 text-center text-sm" style={{ color: 'var(--brand-text-muted)' }}>{t('common.loading')}</PageState>
            ) : recentAlerts.length === 0 ? (
              <div className="p-4 text-center text-sm" style={{ color: 'var(--brand-text-muted)' }}>{t('frame.none')}</div>
            ) : (
              recentAlerts.map(alert => {
                const TypeIcon = alertTypeIcons[alert.alert_type]
                const sev = SEVERITY_STYLES[alert.severity] || SEVERITY_STYLES.info
                return (
                  <button
                    key={alert.id}
                    onClick={() => handleAlertClick(alert)}
                    className="w-full text-left px-4 py-3 transition-colors hover:bg-[var(--brand-surface)]"
                    style={{
                      borderBottom: '1px solid var(--brand-sidebar-border)',
                      opacity: alert.is_read ? 0.6 : 1,
                    }}
                  >
                    <div className="flex gap-2">
                      {TypeIcon
                        ? <TypeIcon size={16} className={`shrink-0 mt-1 ${sev.text}`} aria-hidden="true" />
                        : <span className={`w-1.5 h-1.5 rounded-full shrink-0 mt-2 ${sev.dot}`} />}
                      <div className="min-w-0 flex-1">
                        <div className={`text-sm font-medium truncate ${!alert.is_read ? 'text-white' : ''}`} style={alert.is_read ? { color: 'var(--brand-text-secondary)' } : {}}>
                          {alertTitle(alert, t)}
                        </div>
                        {alert.message && (
                          <div className="text-xs mt-0.5 truncate" style={{ color: 'var(--brand-text-muted)' }}>
                            {alertMessage(alert, t, formatLocale)}
                          </div>
                        )}
                        <div className="text-[10px] mt-1" style={{ color: 'var(--brand-text-muted)' }}>
                          {timeAgo(alert.created_at, t)}
                        </div>
                      </div>
                      {!alert.is_read && <span className="w-2 h-2 rounded-full bg-blue-500 shrink-0 mt-2" />}
                    </div>
                  </button>
                )
              })
            )}
          </div>

          <div className="px-4 py-2.5" style={{ borderTop: '1px solid var(--brand-sidebar-border)' }}>
            <button
              onClick={() => { setIsOpen(false); navigate('/alerts') }}
              className="text-xs font-medium transition-colors w-full text-center"
              style={{ color: 'var(--brand-accent)' }}
            >
              {t('frame.alerts')}
            </button>
          </div>
        </div>
      )}
    </div>
  )
}
