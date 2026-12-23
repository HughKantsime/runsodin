import { renderNamed } from '../../i18n/renderNamed'
import { useTranslation } from '../../contexts/I18nContext'
import { useLicense } from '../../LicenseContext'
import { getCurrentUser } from '../../permissions'
import { fetchAPI } from '../../api/client'
import catalog from './webhookCatalog.json'
import PageState from '../ui/PageState'
import { useState, useEffect } from 'react';
import { Webhook, Plus, Trash2, TestTube, Check, X, MessageSquare } from 'lucide-react';
import toast from 'react-hot-toast';

const titleCase = (id: string) => String(id).toLowerCase().split('_').map(word => word.charAt(0).toUpperCase() + word.slice(1)).join(' ')
function exampleCode(value: string) {
  return <code className="text-[var(--brand-primary)]">{value}</code>
}

const API_BASE = '/api';

type SettingField = 'allow_private' | 'enabled'

function WebhookSetting({ field, label, help }: {
  field: SettingField, label: string, help: string
}) {
  const { t } = useTranslation()
  const path = field === 'enabled' ? '/webhooks/photo-setting' : '/webhooks/network-setting'
  const [allowed, setAllowed] = useState<boolean | null>(null)
  const [saving, setSaving] = useState(false)
  const [error, setError] = useState('')

  useEffect(() => {
    fetchAPI<Partial<Record<SettingField, boolean>>>(path).then(result => setAllowed(result[field] ?? null))
      .catch(() => setError(field === 'enabled' ? t('webhook.could_not_load_the_camera_photo_setting') : t('webhook.could_not_load_the_private_network_setting')))
  }, [path, field, t])

  async function change(value: boolean) {
    setSaving(true)
    setError('')
    try {
      const result = await fetchAPI<Partial<Record<SettingField, boolean>>>(path, { method: 'PUT', body: JSON.stringify({ [field]: value }) })
      setAllowed(result[field] ?? null)
    } catch {
      setError(field === 'enabled' ? t('webhook.could_not_change_the_camera_photo_setting') : t('webhook.could_not_change_the_private_network_setting'))
    } finally {
      setSaving(false)
    }
  }

  return <div>
    <label><input type="checkbox" checked={allowed === true} disabled={allowed === null || saving}
      onChange={e => change(e.target.checked)} /> {label}</label>
    <p className="text-sm text-[var(--brand-text-secondary)]">{help}</p>
    {error && <p role="alert">{error}</p>}
  </div>
}

/**
 * Configure webhook destinations and the events they receive
 */
export default function WebhookSettings() {
  const { t } = useTranslation()
  const [webhooks, setWebhooks] = useState([]);
  const [loading, setLoading] = useState(true);
  const [showAdd, setShowAdd] = useState(false);
  const [newWebhook, setNewWebhook] = useState({ name: '', url: '', webhook_type: 'discord', alert_types: [] });
  const [appToken, setAppToken] = useState('');
  const gotify = newWebhook.webhook_type === 'gotify';
  const user = getCurrentUser();
  const [testing, setTesting] = useState(null);
  const [testResult, setTestResult] = useState(null);

  const enabled = useLicense().hasFeature('webhooks')
  const kindLabel = (id: string) => ({ ntfy: 'ntfy', whatsapp: 'WhatsApp', generic: t('webhook.generic_json') }[id] ?? titleCase(id))
  const kinds = catalog.kinds.map(kindLabel)
  const labelFor = (code: string) => {
    switch (String(code).toLowerCase()) {
      case 'all': return t('webhook.all_alerts_except_print_started_and_first')
      case 'print_complete': return t('alerts.print_complete')
      case 'print_failed': return t('alerts.print_failed')
      case 'print_paused': return t('notify.print_paused')
      case 'print_cancelled': return t('notify.print_cancelled')
      case 'printer_error': return t('webhook.printer_errors')
      case 'spool_low': return t('alerts.spool_low')
      case 'maintenance_overdue': return t('alerts.maintenance_due')
      case 'job_submitted': return t('notify.job_submitted')
      case 'job_approved': return t('notify.job_approved')
      case 'job_rejected': return t('notify.job_rejected')
      case 'spaghetti_detected': return t('webhook.spaghetti_detected')
      case 'first_layer_issue': return t('webhook.first_layer_issue')
      case 'detachment_detected': return t('webhook.detachment_detected')
      case 'bed_cooled': return t('notify.bed_cooled')
      case 'queue_added': return t('webhook.queue_added')
      case 'queue_skipped': return t('webhook.queue_skipped')
      case 'queue_failed_start': return t('webhook.queue_failed_start')
      case 'printer_offline': return t('alert_type.printer_offline')
      case 'first_layer_done': return t('alert_type.first_layer_done')
      case 'print_started': return t('alert_type.print_started')
      case 'system': return t('alert_type.system')
      default: return t.locale === 'en' ? titleCase(code) : code
    }
  }

  useEffect(() => {
    loadWebhooks();
  }, []);

  const getHeaders = () => {
    return { 'Content-Type': 'application/json' };
  };

  const loadWebhooks = async () => {
    try {
      const res = await fetch(`${API_BASE}/webhooks`, { headers: getHeaders(), credentials: 'include' });
      if (res.ok) {
        const data = await res.json();
        setWebhooks(data.map(w => ({
          ...w,
          // null = wildcard selection; opt-in events must be listed.
          alert_types: w.alert_types ? JSON.parse(w.alert_types) : null
        })));
      }
    } catch (err) {
      console.error('Failed to load webhooks:', err);
    } finally {
      setLoading(false);
    }
  };

  const createWebhook = async () => {
    if (gotify && !/^[^\s|]{1,256}$/u.test(appToken)) {
      toast.error(t('webhook.enter_the_gotify_app_token'));
      return;
    }
    try {
      const res = await fetch(`${API_BASE}/webhooks`, {
        method: 'POST',
        headers: getHeaders(),
        credentials: 'include',
        // No selected event means a wildcard: send no selection (null),
        // because an explicit empty list selects nothing.
        body: JSON.stringify({ ...newWebhook, url: gotify ? newWebhook.url + '|' + appToken : newWebhook.url,
          alert_types: newWebhook.alert_types.length ? newWebhook.alert_types : null })
      });
      if (res.ok) {
        setShowAdd(false);
        setAppToken('');
        setNewWebhook({ name: '', url: '', webhook_type: 'discord', alert_types: [] });
        loadWebhooks();
      } else {
        const err = await res.json().catch(() => ({}));
        toast.error(t('webhook.failed_to_create_webhook_error', { error: typeof err.detail === 'string' ? err.detail : `HTTP ${res.status}` }));
      }
    } catch (err) {
      toast.error(t('webhook.failed_to_create_webhook'));
    }
  };

  const deleteWebhook = async (id) => {
    if (!confirm(t('webhook.delete_this_webhook'))) return;
    try {
      await fetch(`${API_BASE}/webhooks/${id}`, { method: 'DELETE', headers: getHeaders(), credentials: 'include' });
      loadWebhooks();
    } catch (err) {
      toast.error(t('webhook.failed_to_delete_webhook'));
    }
  };

  const toggleWebhook = async (id, enabled) => {
    try {
      await fetch(`${API_BASE}/webhooks/${id}`, {
        method: 'PATCH',
        headers: getHeaders(),
        credentials: 'include',
        body: JSON.stringify({ is_enabled: !enabled })
      });
      loadWebhooks();
    } catch (err) {
      toast.error(t('webhook.failed_to_update_webhook'));
    }
  };

  const testWebhook = async (id) => {
    setTesting(id);
    setTestResult(null);
    try {
      const res = await fetch(`${API_BASE}/webhooks/${id}/test`, {
        method: 'POST',
        headers: getHeaders(),
        credentials: 'include',
      });
      const data = await res.json();
      setTestResult({ id, success: data.success, message: data.message });
    } catch (err) {
      setTestResult({ id, success: false, message: err.message });
    } finally {
      setTesting(null);
    }
  };

  const toggleAlertType = (type) => {
    setNewWebhook(prev => ({
      ...prev,
      alert_types: prev.alert_types.includes(type)
        ? prev.alert_types.filter(t => t !== type)
        : [...prev.alert_types, type]
    }));
  };

  if (loading) return <PageState kind="loading" className="text-[var(--brand-text-secondary)]">{t('common.loading')}</PageState>;

  return (
    <div className="space-y-6">
      <div className="flex items-center justify-between">
        <div className="flex items-center gap-3">
          <Webhook className="text-[var(--brand-primary)]" size={24} />
          <div>
            <h3 className="text-lg font-semibold">{t('settings.webhooks')}</h3>
            <p className="text-sm text-[var(--brand-text-secondary)]">{t('webhook.send_alerts_to_kinds', { kinds: t.locale === 'en' ? kinds.join(', ') : new Intl.ListFormat(t.locale).format(kinds) })}</p>
          </div>
        </div>
        <button
          disabled={!enabled}
          onClick={() => setShowAdd(true)}
          className="flex items-center gap-2 px-3 py-1.5 bg-[var(--brand-primary)] hover:bg-[var(--brand-primary)] rounded-md text-sm transition-colors"
        >
          <Plus size={16} />
          {t('webhook.add_webhook')}
        </button>
      </div>

      {!enabled && <p>{t('webhook.webhook_alerts_are_not_part_of_this')}</p>}

      {/* Add Webhook Form */}
      {showAdd && (
        <div className="p-4 bg-[var(--brand-input-bg)] rounded-md space-y-4">
          <div className="grid grid-cols-1 md:grid-cols-2 gap-4">
            <div>
              <label className="block text-sm font-medium mb-1">{t('common.name')}</label>
              <input
                type="text"
                value={newWebhook.name}
                onChange={e => setNewWebhook(prev => ({ ...prev, name: e.target.value }))}
                placeholder={t('webhook.my_discord_server')}
                className="w-full bg-[var(--brand-input-bg)] border border-[var(--brand-card-border)] rounded-md px-3 py-2 text-sm"
              />
            </div>
            <div>
              <label className="block text-sm font-medium mb-1">{t('common.type')}</label>
              <select
                value={newWebhook.webhook_type}
                onChange={e => {
                  const kind = e.target.value
                  setAppToken('')
                  setNewWebhook(prev => ({ ...prev, webhook_type: kind, url: gotify || kind === 'gotify' ? '' : prev.url }))
                }}
                className="w-full bg-[var(--brand-input-bg)] border border-[var(--brand-card-border)] rounded-md px-3 py-2 text-sm"
              >
                {catalog.kinds.map(id => <option key={id} value={id}>{kindLabel(id)}</option>)}
              </select>
            </div>
          </div>
          
          <div>
            <label htmlFor="webhook-url" className="block text-sm font-medium mb-1">{gotify ? t('webhook.server_address') : t('org.webhook_url')}</label>
            <input
              type="text"
              id="webhook-url"
              value={newWebhook.url}
              onChange={e => setNewWebhook(prev => ({ ...prev, url: e.target.value }))}
              placeholder={
                newWebhook.webhook_type === 'discord' ? 'https://discord.com/api/webhooks/...' :
                newWebhook.webhook_type === 'slack' ? 'https://hooks.slack.com/services/...' :
                newWebhook.webhook_type === 'ntfy' ? 'https://ntfy.sh/your-topic' :
                newWebhook.webhook_type === 'telegram' ? 'bot_token|chat_id' :
                newWebhook.webhook_type === 'pushover' ? 'user_key|api_token' :
                newWebhook.webhook_type === 'whatsapp' ? 'phone_number_id|recipient_phone|access_token' :
                'https://...'
              }
              className="w-full bg-[var(--brand-input-bg)] border border-[var(--brand-card-border)] rounded-md px-3 py-2 text-sm font-mono"
            />
            {gotify && <div className="mt-3">
              <label htmlFor="gotify-token" className="block text-sm font-medium mb-1">{t('webhook.app_token')}</label>
              <input id="gotify-token" type="password" autoComplete="new-password" value={appToken}
                onChange={e => setAppToken(e.target.value)}
                className="w-full bg-[var(--brand-input-bg)] border border-[var(--brand-card-border)] rounded-md px-3 py-2 text-sm" />
              <p className="text-xs text-[var(--brand-text-muted)] mt-1">{t('webhook.create_an_application_in_gotify_and_paste')}</p>
            </div>}
            {newWebhook.webhook_type === 'ntfy' && (
              <p className="text-xs text-[var(--brand-text-muted)] mt-1">{t('webhook.enter_your_ntfy_topic_url_a_self')}</p>
            )}
            {newWebhook.webhook_type === 'telegram' && (
              <p className="text-xs text-[var(--brand-text-muted)] mt-1">{renderNamed(t('webhook.format_code_get_a_bot_token_from'), {
                format: exampleCode('bot_token|chat_id'), botFather: exampleCode('@BotFather'), userInfoBot: exampleCode('@userinfobot'),
              })}</p>
            )}
            {newWebhook.webhook_type === 'pushover' && (
              <p className="text-xs text-[var(--brand-text-muted)] mt-1">{renderNamed(t('webhook.format_code_your_pushover_user_key_and'), { code: exampleCode('user_key|api_token') })}</p>
            )}
            {newWebhook.webhook_type === 'whatsapp' && (
              <p className="text-xs text-[var(--brand-text-muted)] mt-1">{renderNamed(t('webhook.format_code_from_your_meta_whatsapp_business'), { code: exampleCode('phone_number_id|recipient_phone|access_token') })}</p>
            )}
          </div>

          <div>
            <label className="block text-sm font-medium mb-2">{t('webhook.alert_types')}</label>
            <div className="flex flex-wrap gap-2">
              {catalog.alertTypes.map(type => (
                <button
                  key={type}
                  onClick={() => toggleAlertType(type)}
                  className={`px-3 py-1 rounded-md text-sm transition-colors ${
                    newWebhook.alert_types.includes(type)
                      ? 'bg-[var(--brand-primary)] text-white'
                      : 'bg-[var(--brand-input-bg)] text-[var(--brand-text-secondary)] hover:bg-[var(--brand-input-bg)]'
                  }`}
                >
                  {labelFor(type)}
                </button>
              ))}
            </div>
            <p className="text-xs text-[var(--brand-text-muted)] mt-1">{t('webhook.leave_empty_to_receive_all_alerts_except')}</p>
          </div>

          <div className="flex justify-end gap-2">
            <button
              onClick={() => { setShowAdd(false); setAppToken('') }}
              className="px-4 py-2 bg-[var(--brand-input-bg)] hover:bg-[var(--brand-input-bg)] rounded-md text-sm"
            >
              {t('common.cancel')}
            </button>
            <button
              onClick={createWebhook}
              disabled={!newWebhook.url || (gotify && !appToken)}
              className="px-4 py-2 bg-[var(--brand-primary)] hover:bg-[var(--brand-primary)] rounded-md text-sm disabled:opacity-50"
            >
              {t('webhook.create_webhook')}
            </button>
          </div>
        </div>
      )}

      {enabled && user?.role === 'admin' && !user.group_id && <>
        <WebhookSetting field="allow_private"
          label={t('webhook.allow_gotify_ntfy_and_generic_webhooks_to')}
          help={t('webhook.turning_this_on_lets_platform_administrators_send')} />
        <WebhookSetting field="enabled"
          label={t('webhook.attach_a_camera_photo_to_alerts_experimental')}
          help={t('webhook.odin_can_send_a_camera_still_to')} />
      </>}

      {/* Webhook List */}
      <div className="space-y-3">
        {webhooks.length === 0 && !showAdd && (
          <div className="text-center py-8 text-[var(--brand-text-muted)]">
            <MessageSquare size={32} className="mx-auto mb-2 opacity-50" />
            <p>{t('webhook.no_webhooks_configured')}</p>
          </div>
        )}

        {webhooks.map(webhook => (
          <div key={webhook.id} className="p-4 bg-[var(--brand-input-bg)] rounded-md">
            <div className="flex items-center justify-between">
              <div className="flex items-center gap-3">
                <div className={`w-2 h-2 rounded-full ${webhook.is_enabled ? 'bg-green-500' : 'bg-[var(--brand-input-bg)]'}`} />
                <div>
                  <div className="font-medium">{webhook.name}</div>
                  <div className="text-xs text-[var(--brand-text-muted)] capitalize">{webhook.webhook_type}</div>
                  <div className="break-all text-xs text-[var(--brand-text-muted)]">{webhook.destination}</div>
                </div>
              </div>
              <div className="flex items-center gap-2">
                {testResult?.id === webhook.id && (
                  <span className={`text-xs ${testResult.success ? 'text-green-400' : 'text-red-400'}`}>
                    {testResult.success ? <Check size={14} className="inline" /> : <X size={14} className="inline" />}
                    {testResult.message}
                  </span>
                )}
                <button
                  onClick={() => testWebhook(webhook.id)}
                  disabled={!enabled || testing === webhook.id}
                  className="p-2 text-[var(--brand-text-secondary)] hover:text-[var(--brand-primary)] hover:bg-[var(--brand-input-bg)] rounded-md transition-colors"
                  title={t('webhook.test')}
                >
                  <TestTube size={16} className={testing === webhook.id ? 'animate-pulse' : ''} />
                </button>
                <button
                  disabled={!enabled}
                  onClick={() => toggleWebhook(webhook.id, webhook.is_enabled)}
                  className={`px-3 py-1 rounded-md text-xs ${
                    webhook.is_enabled ? 'bg-green-900/50 text-green-400' : 'bg-[var(--brand-input-bg)] text-[var(--brand-text-secondary)]'
                  }`}
                >
                  {enabled && webhook.is_enabled ? t('auditIntegrity.enabled') : t('admin.disabled')}
                </button>
                <button aria-label={t('webhook.delete_webhook')}
                  onClick={() => deleteWebhook(webhook.id)}
                  className="p-2 text-[var(--brand-text-secondary)] hover:text-red-400 hover:bg-red-900/50 rounded-md transition-colors"
                >
                  <Trash2 size={16} />
                </button>
              </div>
            </div>
            {webhook.alert_types === null ? (
              <div className="mt-2 text-xs text-[var(--brand-text-muted)]">{t('webhook.all_alerts_except_print_started_and_first')}</div>
            ) : webhook.alert_types?.length > 0 ? (
              <div className="mt-2 flex flex-wrap gap-1">
                {webhook.alert_types.map(type => (
                  <span key={type} className="px-2 py-0.5 bg-[var(--brand-input-bg)] rounded-md text-xs text-[var(--brand-text-secondary)]">
                    {labelFor(type)}
                  </span>
                ))}
              </div>
            ) : (
              <div className="mt-2 text-xs text-[var(--brand-text-muted)]">{t('webhook.no_alerts_selected')}</div>
            )}
          </div>
        ))}
      </div>
    </div>
  );
}
