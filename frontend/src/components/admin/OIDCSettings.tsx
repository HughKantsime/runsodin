import { useTranslation } from '../../contexts/I18nContext'
import OIDCGroupSettings from './OIDCGroupSettings'
import PageState from '../ui/PageState'
import { useCallback, useEffect, useState } from 'react'
import { ExternalLink, Eye, EyeOff, Save, ShieldCheck } from 'lucide-react'
import { oidc, orgs, type OIDCConfig, type OIDCProviderType } from '../../api'
import { useLicense } from '../../LicenseContext'
import type { Organization } from '../../types'
import { Button, Card, Input, Select, Switch } from '../ui'

const DEFAULT_CONFIG: OIDCConfig = {
  group_mapping: { claim: 'groups', rules: [], only_listed: false, update_roles: false },
  is_enabled: false,
  display_name: 'Microsoft Entra ID',
  client_id: '',
  tenant_id: '',
  discovery_url: '',
  scopes: 'openid profile email',
  auto_create_users: false,
  default_role: 'viewer',
  default_group_id: null,
  provider_type: 'microsoft',
  allowed_domains: '',
  has_client_secret: false,
}

const PROVIDERS: Record<OIDCProviderType, { name: string; discovery: string; help: string }> = {
  microsoft: {
    name: 'Microsoft Entra ID',
    discovery: '',
    help: 'https://learn.microsoft.com/en-us/entra/identity-platform/quickstart-register-app',
  },
  google: {
    name: 'Google Workspace',
    discovery: 'https://accounts.google.com/.well-known/openid-configuration',
    help: 'https://developers.google.com/identity/openid-connect/openid-connect',
  },
  generic: {
    name: 'Single Sign-On',
    discovery: '',
    help: 'https://openid.net/developers/how-connect-works/',
  },
}

export default function OIDCSettings() {
  const { t } = useTranslation()
  const hasOrganizations = useLicense().hasFeature('user_groups')
  const [config, setConfig] = useState<OIDCConfig>(DEFAULT_CONFIG)
  const [organizations, setOrganizations] = useState<Organization[]>([])
  const [clientSecret, setClientSecret] = useState('')
  const [showSecret, setShowSecret] = useState(false)
  const [loading, setLoading] = useState(true)
  const [saving, setSaving] = useState(false)
  const [configLoadError, setConfigLoadError] = useState<string | null>(null)
  const [organizationError, setOrganizationError] = useState<string | null>(null)
  const [refreshingOrganizations, setRefreshingOrganizations] = useState(false)
  const [message, setMessage] = useState<{ type: 'success' | 'error'; text: string } | null>(null)

  const loadConfig = useCallback(() => {
    setLoading(true)
    setConfigLoadError(null)
    return oidc.getConfig()
      .then((loaded) => {
        if (!('configured' in loaded && loaded.configured === false)) setConfig({ ...DEFAULT_CONFIG, ...loaded })
      })
      .catch((error) => setConfigLoadError(error instanceof Error ? error.message : t('oidc.unable_to_load_sso_settings')))
      .finally(() => setLoading(false))
  }, [])

  const refreshOrganizations = useCallback(async () => {
    setRefreshingOrganizations(true)
    setOrganizationError(null)
    try {
      setOrganizations(await orgs.list())
    } catch (error) {
      setOrganizationError(error instanceof Error ? error.message : t('oidc.unable_to_load_organizations'))
    } finally {
      setRefreshingOrganizations(false)
    }
  }, [])

  useEffect(() => {
    void loadConfig()
  }, [loadConfig])

  useEffect(() => {
    if (hasOrganizations) void refreshOrganizations()
  }, [hasOrganizations, refreshOrganizations])

  const change = <K extends keyof OIDCConfig>(field: K, value: OIDCConfig[K]) => {
    setConfig((current) => ({ ...current, [field]: value }))
    setMessage(null)
  }

  const changeProvider = (provider: OIDCProviderType) => {
    const preset = PROVIDERS[provider]
    setConfig((current) => ({
      ...current,
      provider_type: provider,
      display_name: preset.name,
      discovery_url: preset.discovery,
      tenant_id: provider === 'microsoft' ? current.tenant_id : '',
      allowed_domains: provider === 'google' ? current.allowed_domains : '',
      scopes: 'openid profile email',
    }))
    setMessage(null)
  }

  const save = async () => {
    setSaving(true)
    setMessage(null)
    try {
      const { default_group_id, ...settings } = config
      await oidc.updateConfig({
        ...settings,
        ...(hasOrganizations ? { default_group_id } : {}),
        ...(clientSecret ? { client_secret: clientSecret } : {}),
      })
      setClientSecret('')
      const loaded = await oidc.getConfig()
      if ('configured' in loaded && loaded.configured === false) throw new Error(t('oidc.sso_configuration_was_not_persisted_please_retry'))
      setConfig({ ...DEFAULT_CONFIG, ...loaded })
      setMessage({ type: 'success', text: t('oidc.single_sign_on_configuration_saved') })
    } catch (error) {
      setMessage({ type: 'error', text: error instanceof Error ? error.message : t('oidc.unable_to_save_sso_settings') })
    } finally {
      setSaving(false)
    }
  }

  if (loading) return <p className="text-sm text-[var(--brand-text-secondary)]">{t('oidc.loading_single_sign_on_settings')}</p>
  if (configLoadError) return (
    <PageState kind="error" className="space-y-3">
      <p role="alert" className="text-sm text-[var(--status-failed)]">{t('oidc.unable_to_load_sso_configuration_error', { error: configLoadError })}</p>
      <Button onClick={() => void loadConfig()}>{t('oidc.retry_loading_configuration')}</Button>
    </PageState>
  )

  const provider = PROVIDERS[config.provider_type]
  return (
    <div className="space-y-5">
      <div className="flex items-start gap-3">
        <ShieldCheck className="mt-0.5 shrink-0 text-[var(--brand-primary)]" size={22} aria-hidden="true" />
        <div>
          <h3 className="font-semibold text-[var(--brand-text-primary)]">{t('settings.single_sign_on')}</h3>
          <p className="mt-1 text-sm text-[var(--brand-text-secondary)]">
            {t('oidc.configure_one_identity_provider_for_this_odin')}
          </p>
        </div>
      </div>

      <Card className="space-y-4 border border-[var(--brand-card-border)]">
        <Switch
          label={t('oidc.enable_single_sign_on')}
          description={t('oidc.show_sign_in_with_value_on_the', { value: config.display_name || provider.name })}
          checked={config.is_enabled}
          onChange={(event) => change('is_enabled', event.target.checked)}
        />
      </Card>

      <div className="grid gap-4 md:grid-cols-2">
        <Select
          label={t('oidc.identity_provider')}
          value={config.provider_type}
          onChange={(event) => changeProvider(event.target.value as OIDCProviderType)}
          options={[
            { value: 'microsoft', label: 'Microsoft Entra ID' },
            { value: 'google', label: 'Google Workspace' },
            { value: 'generic', label: t('oidc.generic_openid_connect') },
          ]}
        />
        <Input label={t('oidc.login_button_label')} value={config.display_name} onChange={(event) => change('display_name', event.target.value)} placeholder={provider.name} />
      </div>

      <div className="grid gap-4 md:grid-cols-2">
        <Input label={t('oidc.oauth_client_id')} value={config.client_id} onChange={(event) => change('client_id', event.target.value)} autoComplete="off" className="font-mono" />
        <div>
          <Input
            label={config.has_client_secret ? t('oidc.oauth_client_secret_configured') : t('oidc.oauth_client_secret')}
            type={showSecret ? 'text' : 'password'}
            value={clientSecret}
            onChange={(event) => setClientSecret(event.target.value)}
            autoComplete="new-password"
            placeholder={config.has_client_secret ? t('oidc.leave_blank_to_keep_current_secret') : t('oidc.enter_client_secret')}
            className="pr-10 font-mono"
          />
          <Button type="button" variant="ghost" size="icon" aria-label={showSecret ? t('oidc.hide_client_secret') : t('oidc.show_client_secret')} onClick={() => setShowSecret((shown) => !shown)} className="float-right -mt-9 mr-1" icon={showSecret ? EyeOff : Eye} />
        </div>
      </div>

      {config.provider_type === 'microsoft' && (
        <Input label={t('oidc.microsoft_directory_tenant_id')} value={config.tenant_id} onChange={(event) => change('tenant_id', event.target.value)} placeholder={t('oidc.directory_tenant_uuid_or_domain')} className="font-mono" />
      )}

      {config.provider_type === 'google' && (
        <Input label={t('oidc.allowed_google_workspace_domains')} value={config.allowed_domains} onChange={(event) => change('allowed_domains', event.target.value)} placeholder="school.example.org" className="font-mono" />
      )}

      <Input
        label={t('oidc.oidc_discovery_url')}
        value={config.discovery_url}
        onChange={(event) => change('discovery_url', event.target.value)}
        placeholder={config.provider_type === 'microsoft' ? t('oidc.leave_blank_for_microsoft_commercial_cloud') : 'https://provider.example/.well-known/openid-configuration'}
        className="font-mono text-xs"
      />

      <div className="grid gap-4 md:grid-cols-2">
        <Input label={t('oidc.login_scopes')} value={config.scopes} onChange={(event) => change('scopes', event.target.value)} className="font-mono" />
        {hasOrganizations && <Select label={t('oidc.odin_tenant_for_sso_users')} value={config.default_group_id ?? ''} onChange={(event) => change('default_group_id', event.target.value ? Number(event.target.value) : null)}>
          <option value="">{t('oidc.select_a_tenant')}</option>
          {organizations.map((organization) => <option key={organization.id} value={organization.id}>{organization.name}</option>)}
        </Select>}
      </div>

      {hasOrganizations && <div className="space-y-2 text-sm text-[var(--brand-text-secondary)]">
        <p>{t('oidc.an_odin_tenant_is_an_organization_in')}</p>
        {!refreshingOrganizations && !organizationError && organizations.length === 0 && (
          <p>{t('oidc.no_organizations_yet_open_organizations_on_this')}</p>
        )}
        {organizationError && <p role="alert" className="text-[var(--status-failed)]">{t('oidc.unable_to_load_tenants_error', { error: organizationError })}</p>}
        <Button variant="secondary" loading={refreshingOrganizations} onClick={() => void refreshOrganizations()}>{t('oidc.refresh_tenant_list')}</Button>
      </div>}

      <Card className="border border-[var(--brand-card-border)]">
        <Switch
          label={t('oidc.create_new_sso_users')}
          description={config.group_mapping.rules.length ? t('oidc.new_users_start_as_viewers_unless_a')
            : hasOrganizations ? t('oidc.new_users_start_as_viewers_in_the') : t('oidc.new_users_are_created_as_viewers')}
          checked={config.auto_create_users}
          onChange={(event) => change('auto_create_users', event.target.checked)}
        />
      </Card>

      <OIDCGroupSettings mapping={config.group_mapping} onChange={value => change('group_mapping', value)}
        organizations={hasOrganizations ? organizations : null}
        organizationsReady={!refreshingOrganizations && !organizationError} />

      {message && (
        <div role={message.type === 'error' ? 'alert' : 'status'} className={`rounded-md border p-3 text-sm ${message.type === 'error' ? 'border-[var(--status-failed)] text-[var(--status-failed)]' : 'border-[var(--status-completed)] text-[var(--status-completed)]'}`}>
          {message.text}
        </div>
      )}

      <div className="flex flex-col-reverse gap-3 sm:flex-row sm:items-center sm:justify-between">
        <a href={provider.help} target="_blank" rel="noopener noreferrer" className="inline-flex items-center gap-1.5 text-sm text-[var(--brand-primary)] hover:text-[var(--brand-accent)] focus-visible:outline-hidden focus-visible:ring-2 focus-visible:ring-[var(--brand-primary)]">
          {t('oidc.provider_setup_documentation')} <ExternalLink size={14} aria-hidden="true" />
        </a>
        <Button icon={Save} loading={saving} onClick={save}>{t('oidc.save_configuration')}</Button>
      </div>
    </div>
  )
}
