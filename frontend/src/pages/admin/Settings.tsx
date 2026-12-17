import { useTranslation } from '../../contexts/I18nContext'
import { useState } from 'react'
import { useSearchParams } from 'react-router-dom'
import { useQuery } from '@tanstack/react-query'
import { Bell, Settings as SettingsIcon, Users, Shield, Palette, Key, Webhook, Database, Eye, ScrollText, FileText, Lock } from 'lucide-react'
import { ChevronDown, ChevronRight } from 'lucide-react'
import Admin from './Admin'
import Permissions from './Permissions'
import Branding from './Branding'
import OIDCSettings from '../../components/admin/OIDCSettings'
import RosterSettings from '../../components/admin/RosterSettings'
import AutomationHooks from '../../components/admin/AutomationHooks'
import WebhookSettings from '../../components/admin/WebhookSettings'
import GroupManager from '../../components/admin/GroupManager'
import { getCurrentUser } from '../../permissions'
import SessionManager from '../../components/auth/SessionManager'
import BudgetCard from '../../components/admin/BudgetCard'
import QuotaManager from '../../components/admin/QuotaManager'
import IPAllowlistSettings from '../../components/admin/IPAllowlistSettings'
import OrgManager from '../../components/admin/OrgManager'
import LogViewer from '../../components/admin/LogViewer'
import NotificationsTab from '../../components/admin/NotificationsTab'
import FilamentCatalogueSettings from '../../components/admin/FilamentCatalogueSettings'
import CustomFieldsSettings from '../../components/admin/CustomFieldsSettings'
import GeneralTab from '../../components/admin/GeneralTab'
import VisionSettingsTab from '../../components/admin/VisionSettingsTab'
import SystemTab from '../../components/admin/SystemTab'
import AuditIntegritySettings from '../../components/admin/AuditIntegritySettings'
import LicenseTab from '../../components/admin/LicenseTab'
import { useLicense } from '../../LicenseContext'
import ProBadge from '../../components/shared/ProBadge'
import RequiresLicense from '../../components/shared/RequiresLicense'
import { pricingConfig } from '../../api'
import { PageHeader, TabBar } from '../../components/ui'
import ScrollTabs from '../../components/ui/ScrollTabs'

function AccessAccordion({ title, icon: Icon, children, defaultOpen = false }: { title: string; icon?: any; children: React.ReactNode; defaultOpen?: boolean }) {
  const [open, setOpen] = useState(defaultOpen)
  return (
    <div className="border border-[var(--brand-card-border)] rounded-md overflow-hidden">
      <button
        aria-expanded={open}
        onClick={() => setOpen(!open)}
        className="w-full flex items-center gap-2 px-4 py-3 bg-[var(--brand-card-bg)] hover:bg-[var(--brand-input-bg)]/70 transition-colors text-left"
      >
        {Icon && <Icon size={16} className="text-[var(--brand-primary)]" />}
        <span className="font-medium text-sm">{title}</span>
        {open ? <ChevronDown size={14} className="ml-auto text-[var(--brand-text-muted)]" /> : <ChevronRight size={14} className="ml-auto text-[var(--brand-text-muted)]" />}
      </button>
      {open && <div className="p-4 md:p-6 border-t border-[var(--brand-card-border)]">{children}</div>}
    </div>
  )
}


export default function Settings() {
  const { t } = useTranslation()
  // Deep links such as the system-notice banner's /settings?tab=system#backups.
  const [searchParams] = useSearchParams()
  const [activeTab, setActiveTab] = useState(() => {
    const requested = searchParams.get('tab')
    return requested && ['general', 'filaments', 'notifications', 'access', 'integrations', 'vision', 'branding', 'license', 'system', 'logs'].includes(requested) ? requested : 'general'
  })
  const lic = useLicense()
  const { data: pricingData } = useQuery({
    queryKey: ['pricing-config'],
    queryFn: () => pricingConfig.get(),
    refetchInterval: 30000,
  })
  const uiMode = pricingData?.ui_mode || 'advanced'

  // Access stays open on every tier. Individual sections apply their own license checks.
  const PRO_TABS = ['integrations', 'branding']
  const ALL_TABS = [
    { id: 'general', label: t('settings.general'), icon: SettingsIcon },
    { id: 'filaments', label: t('floor.filaments'), icon: Palette },
    { id: 'notifications', label: t('settings.notifications'), icon: Bell },
    { id: 'access', label: t('settings.access'), icon: Users },
    { id: 'integrations', label: t('settings.integrations'), icon: Webhook },
    ...(uiMode === 'advanced' ? [{ id: 'vision', label: 'Vigil AI', icon: Eye }] : []),
    { id: 'branding', label: t('nav.branding'), icon: Palette },
    { id: 'license', label: t('settings.license'), icon: FileText },
    { id: 'system', label: t('settings.system'), icon: Database },
    { id: 'logs', label: t('settings.logs'), icon: ScrollText },
  ]
  const TABS = ALL_TABS.map(t => ({
    ...t,
    disabled: !lic.isPro && PRO_TABS.includes(t.id),
  }))
  // A deep link (?tab=...) gets the same gating as the tab bar: a tab that is
  // disabled for this license or hidden in this view opens General instead.
  const shownTab = TABS.find(t => t.id === activeTab && !t.disabled) ? activeTab : 'general'

  return (
    <div className="p-4 md:p-6">
      <PageHeader icon={SettingsIcon} title={t('settings.title')} subtitle={t('settings.configure_your_print_farm')} />

      {/* Tab Bar */}
      <ScrollTabs className="mb-6 overflow-x-auto pb-1 -mx-1 px-1" fadeClassName="from-[var(--brand-card-bg)]">
        <TabBar
          tabs={TABS.map(t => ({ value: t.id, label: t.label, icon: t.icon }))}
          active={shownTab}
          onChange={(val) => {
            const tab = TABS.find(t => t.id === val)
            if (!tab?.disabled) setActiveTab(val)
          }}
        />
      </ScrollTabs>

      {/* ==================== GENERAL TAB ==================== */}
      {shownTab === 'general' && <GeneralTab />}
      {shownTab === 'filaments' && <div className="space-y-8"><FilamentCatalogueSettings /><CustomFieldsSettings /></div>}

      {/* ==================== NOTIFICATIONS TAB ==================== */}
      {shownTab === 'notifications' && <NotificationsTab />}

      {/* ==================== ACCESS TAB (Users + Permissions + SSO + MFA) ==================== */}
      {shownTab === 'access' && <div className="max-w-4xl space-y-3">
        <AccessAccordion title={t('settings.users_groups')} icon={Users} defaultOpen>
          <Admin />
          <div className="border-t border-[var(--brand-card-border)] pt-6 mt-6">
            <GroupManager />
          </div>
        </AccessAccordion>
        <AccessAccordion title={t('nav.permissions')} icon={Shield}>
          {lic.hasFeature('permissions') ? <Permissions /> : <RequiresLicense what={t('settings.custom_role_permissions')} />}
        </AccessAccordion>
        <AccessAccordion title={t('settings.single_sign_on')} icon={Key}>
          {lic.hasFeature('sso') ? <OIDCSettings /> : <RequiresLicense what={t('settings.single_sign_on_oidc')} />}
        </AccessAccordion>
        {getCurrentUser()?.role === 'admin' && <AccessAccordion title={t('settings.sessions')} icon={Users}>
          <SessionManager admin />
        </AccessAccordion>}
        <AccessAccordion title={t('settings.quotas_restrictions')} icon={Shield}>
          {lic.hasFeature('print_quotas') && <><BudgetCard groupId={getCurrentUser()?.group_id ?? null} /><QuotaManager /></>}
          <div className={`${lic.hasFeature('print_quotas') ? 'border-t pt-6 mt-6 ' : ''}border-[var(--brand-card-border)]`}>
            <IPAllowlistSettings />
          </div>
        </AccessAccordion>
        <AccessAccordion title={t('settings.organizations')} icon={Users}>
          <OrgManager />
        </AccessAccordion>
      </div>}

      {/* ==================== INTEGRATIONS TAB (Webhooks) ==================== */}
      {shownTab === 'integrations' && <div className="max-w-4xl">
        <WebhookSettings />
        <AutomationHooks />
        <AuditIntegritySettings />
        {lic.hasFeature('roster_sync') && getCurrentUser()?.role === 'admin' && getCurrentUser()?.group_id != null && <RosterSettings />}
      </div>}

      {/* ==================== VISION AI TAB ==================== */}
      {shownTab === 'vision' && <VisionSettingsTab />}

      {/* ==================== BRANDING TAB ==================== */}
      {shownTab === 'branding' && <Branding />}

      {/* ==================== LICENSE TAB ==================== */}
      {shownTab === 'license' && <div className="max-w-4xl"><LicenseTab /></div>}

      {/* ==================== SYSTEM TAB ==================== */}
      {shownTab === 'system' && <SystemTab />}

      {/* ==================== LOGS TAB ==================== */}
      {shownTab === 'logs' && <div className="max-w-6xl">
        <div className="bg-[var(--brand-card-bg)] rounded-md border border-[var(--brand-card-border)] p-4 md:p-6">
          <div className="flex items-center gap-2 md:gap-3 mb-4">
            <ScrollText size={18} className="text-[var(--brand-primary)]" />
            <h2 className="text-base md:text-lg font-semibold">{t('settings.application_logs')}</h2>
          </div>
          <LogViewer />
        </div>
      </div>}
    </div>
  )
}
