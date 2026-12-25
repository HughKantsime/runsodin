import type { Translate } from '../../i18n/translate'
import { useTranslation } from '../../contexts/I18nContext'
import { useState } from 'react'
import { NavLink, useLocation } from 'react-router-dom'
import {
  LayoutDashboard,
  Printer,
  ListTodo,
  Video,
  Menu,
  X,
  Circle,
  BarChart3,
  Settings,
  Upload,
  Calendar,
  ShoppingCart,
  Box, Layers,
  Wrench,
  Archive,
  Bell,
  Eye,
} from 'lucide-react'
import clsx from 'clsx'
import useNavigationAccess from '../../hooks/useNavigationAccess'
import { canAccessPage, canDo } from '../../permissions'
import DialogSurface from './DialogSurface'

const primaryTabs = (t: Translate) => [
  { to: '/', icon: LayoutDashboard, label: t('nav.dashboard'), page: 'dashboard' },
  { to: '/printers', icon: Printer, label: t('nav.printers'), page: 'printers' },
  { to: '/jobs', icon: ListTodo, label: t('nav.jobs'), page: 'jobs' },
  { to: '/cameras', icon: Video, label: t('nav.cameras'), page: 'cameras' },
]

const moreTabs = (t: Translate) => [
  { to: '/upload', icon: Upload, label: t('nav.upload'), page: 'upload' },
  { to: '/timeline', icon: Calendar, label: t('nav.timeline'), page: 'timeline' },
  { to: '/orders', icon: ShoppingCart, label: t('nav.orders') },
  { to: '/models', icon: Box, label: t('nav.models'), page: 'models' },
  { to: '/plate-plans', icon: Layers, label: t('nav.plate_plans'), page: 'models' },
  { to: '/spools', icon: Circle, label: t('nav.spools'), page: 'spools' },
  { to: '/alerts', icon: Bell, label: t('nav.alerts') },
  { to: '/detections', icon: Eye, label: t('nav.detections') },
  { to: '/archives', icon: Archive, label: t('nav.archives') },
  { to: '/analytics', icon: BarChart3, label: t('nav.analytics') },
  { to: '/maintenance', icon: Wrench, label: t('nav.maintenance') },
  { to: '/settings', icon: Settings, label: t('nav.settings'), page: 'settings' },
]

export default function MobileBottomNav() {
  const { t } = useTranslation()
  const { lic, showOrders, showMaintenance, showAnalytics } = useNavigationAccess()
  const primaryItems = primaryTabs(t).filter(item => canAccessPage(item.page))
  const moreItems = moreTabs(t).filter(item =>
    (!item.page || canAccessPage(item.page)) &&
    (item.to !== '/orders' || showOrders) &&
    (item.to !== '/maintenance' || showMaintenance) &&
    (item.to !== '/analytics' || showAnalytics) &&
    (item.to !== '/plate-plans' || (lic.hasFeature('plate_planner') && canDo('plate_plans.manage'))))

  return <MobileBottomBar primaryItems={primaryItems} moreItems={moreItems} />
}

export function MobileBottomBar({ primaryItems, moreItems }: {
  primaryItems: ReturnType<typeof primaryTabs>
  moreItems: ReturnType<typeof moreTabs>
}) {
  const { t } = useTranslation()
  const [moreOpen, setMoreOpen] = useState(false)
  const { pathname } = useLocation()
  const hasMore = moreItems.length > 0

  // Check if current path is in the "more" menu
  const isMoreActive = moreItems.some(item => pathname === item.to || pathname.startsWith(item.to + '/'))

  return (
    <>
      {/* More menu overlay */}
      {hasMore && moreOpen && (
        <div className="fixed inset-0 z-40 md:hidden" onClick={() => setMoreOpen(false)}>
          <div className="absolute inset-0 bg-black/50" />
          <DialogSurface
            onEscape={() => setMoreOpen(false)}
            role="dialog"
            aria-modal="true"
            aria-label={t('frame.navigation_more')}
            className="absolute bottom-16 left-0 right-0 bg-[var(--brand-card-bg)] border-t border-[var(--brand-card-border)] rounded-t-xl p-3 max-h-[60vh] overflow-y-auto"
            onClick={(e) => e.stopPropagation()}
          >
            <div className="flex items-center justify-between mb-3 px-1">
              <span className="text-xs font-semibold text-[var(--brand-text-secondary)] uppercase tracking-wider">{t('frame.more')}</span>
              <button onClick={() => setMoreOpen(false)} aria-label={t('frame.close_more')} className="p-1 text-[var(--brand-text-muted)]">
                <X size={16} aria-hidden="true" />
              </button>
            </div>
            <div className="grid grid-cols-3 gap-1">
              {moreItems.map(({ to, icon: Icon, label }) => (
                <NavLink
                  key={to}
                  to={to}
                  onClick={() => setMoreOpen(false)}
                  className={({ isActive }) => clsx(
                    'flex flex-col items-center gap-1.5 py-3 px-2 rounded-lg text-center transition-colors',
                    isActive
                      ? 'bg-[var(--brand-sidebar-active-bg)] text-[var(--brand-primary)]'
                      : 'text-[var(--brand-text-secondary)] active:bg-[var(--brand-surface)]'
                  )}
                  style={{ touchAction: 'manipulation' }}
                >
                  <Icon size={20} />
                  <span className="text-[10px] font-medium leading-tight">{label}</span>
                </NavLink>
              ))}
            </div>
          </DialogSurface>
        </div>
      )}

      {/* Bottom nav bar */}
      <nav
        className="fixed bottom-0 left-0 right-0 z-30 md:hidden bg-[var(--brand-sidebar-bg)] border-t border-[var(--brand-sidebar-border)]"
        style={{ touchAction: 'manipulation', paddingBottom: 'env(safe-area-inset-bottom)' }}
      >
        <div className="flex items-stretch justify-around h-14">
          {primaryItems.map(({ to, icon: Icon, label }) => (
            <NavLink
              key={to}
              to={to}
              end={to === '/'}
              className={({ isActive }) => clsx(
                'flex flex-col items-center justify-center flex-1 gap-0.5 transition-colors',
                isActive
                  ? 'text-[var(--brand-primary)]'
                  : 'text-[var(--brand-text-muted)]'
              )}
            >
              <Icon size={20} />
              <span className="text-[10px] font-medium">{label}</span>
            </NavLink>
          ))}
          {hasMore && (
            <button
              onClick={() => setMoreOpen(!moreOpen)}
              className={clsx(
                'flex flex-col items-center justify-center flex-1 gap-0.5 transition-colors',
                moreOpen || isMoreActive
                  ? 'text-[var(--brand-primary)]'
                  : 'text-[var(--brand-text-muted)]'
              )}
            >
              <Menu size={20} />
              <span className="text-[10px] font-medium">{t('frame.more')}</span>
            </button>
          )}
        </div>
      </nav>
    </>
  )
}
