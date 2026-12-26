import { materialLabel } from '../../utils/shared'
import { useTranslation } from '../../contexts/I18nContext'
import { AlertQuietHoursZone } from './AlertQuietHoursZone'
import PageState from '../ui/PageState'
import { useState } from 'react'
import { useQuery, useMutation, useQueryClient } from '@tanstack/react-query'
import { Plus, Trash2, Users, UserPlus, Printer, Building2, X, Settings, Save } from 'lucide-react'
import toast from 'react-hot-toast'
import type { OrgCreate } from '../../types'
import { orgs } from '../../api'
import { canDo } from '../../permissions'
import { Button, Input } from '../ui'

const FILAMENT_TYPES = ['PLA', 'PETG', 'PCTG', 'ABS', 'ASA', 'TPU', 'PA', 'PC']
const WEBHOOK_TYPES = ['generic', 'discord', 'slack', 'ntfy', 'telegram']

export default function OrgManager() {
  const { t } = useTranslation()
  const queryClient = useQueryClient()
  const [showCreate, setShowCreate] = useState(false)
  const [name, setName] = useState('')
  const [addMemberId, setAddMemberId] = useState({})
  const [addPrinterId, setAddPrinterId] = useState({})
  const [expandedSettings, setExpandedSettings] = useState(null)

  const { data: orgList, isLoading } = useQuery({
    queryKey: ['orgs'],
    queryFn: orgs.list,
  })

  const { data: printerList } = useQuery({
    queryKey: ['printers-for-orgs'],
    queryFn: async () => {
      const res = await fetch('/api/printers', { credentials: 'include' })
      return res.ok ? res.json() : []
    },
  })

  // v1.8.8 audit: every mutation gets an onError so operators see why
  // a click didn't take, instead of walking away assuming it did.
  const mutErr = (label: string) => (err: any) =>
    toast.error(`${label}: ${err?.message || t('common.unknown_error')}`)

  const createOrg = useMutation({
    mutationFn: (data: OrgCreate) => orgs.create(data),
    onSuccess: () => { queryClient.invalidateQueries({ queryKey: ['orgs'] }); setShowCreate(false); setName('') },
    onError: mutErr(t('org.create_organization_failed')),
  })

  const deleteOrg = useMutation({
    mutationFn: (id: number) => orgs.delete(id),
    onSuccess: () => queryClient.invalidateQueries({ queryKey: ['orgs'] }),
    onError: mutErr(t('org.delete_organization_failed')),
  })

  const addMember = useMutation({
    mutationFn: ({ orgId, userId }: { orgId: number; userId: number }) => orgs.addMember(orgId, userId),
    onSuccess: () => Promise.all([
      queryClient.invalidateQueries({ queryKey: ['orgs'] }),
      queryClient.invalidateQueries({ queryKey: ['org-member-candidates'] }),
    ]),
    onError: mutErr(t('org.add_member_failed')),
  })

  const assignPrinter = useMutation({
    mutationFn: ({ orgId, printerId }: { orgId: number; printerId: number }) => orgs.assignPrinter(orgId, printerId),
    onSuccess: () => queryClient.invalidateQueries({ queryKey: ['orgs'] }),
    onError: mutErr(t('org.assign_printer_failed')),
  })

  const updateSettings = useMutation({
    mutationFn: ({ orgId, data }) => orgs.updateSettings(orgId, data),
    onSuccess: (_, { orgId }) => {
      queryClient.invalidateQueries({ queryKey: ['org-settings', orgId] })
    },
    // A Telegram address is refused in the server's own words (what the field must hold), shown as is.
    onError: (err: any, variables: any) => variables?.plainReason && err?.message
      ? toast.error(err.message)
      : mutErr(t('org.save_settings_failed'))(err),
  })

  if (!canDo('settings.edit')) return null

  return (
    <div>
      <div className="flex items-center justify-between mb-4">
        <div className="flex items-center gap-2">
          <Building2 size={18} className="text-[var(--brand-primary)]" />
          <h2 className="text-lg font-display font-semibold">{t('settings.organizations')}</h2>
        </div>
        <Button variant="primary" size="sm" icon={Plus} onClick={() => setShowCreate(true)}>
          {t('org.new_org')}
        </Button>
      </div>

      {showCreate && (
        <div className="mb-4 p-3 bg-[var(--brand-input-bg)] rounded-md border border-[var(--brand-card-border)]">
          <div className="flex items-center gap-2">
            <Input aria-label={t('org.organization_name')}
              type="text"
              value={name}
              onChange={(e) => setName(e.target.value)}
              placeholder={t('org.organization_name')}
              className="flex-1 bg-[var(--brand-card-bg)]"
            />
            <Button
              variant="primary"
              size="md"
              loading={createOrg.isPending}
              disabled={!name.trim()}
              onClick={() => createOrg.mutate({ name })}
            >
              {t('common.create')}
            </Button>
            <Button aria-label={t('org.close_new_organization_form')} variant="ghost" size="icon" icon={X} onClick={() => setShowCreate(false)} />
          </div>
        </div>
      )}

      {isLoading && <PageState kind="loading" className="text-sm text-[var(--brand-text-muted)] py-4">{t('common.loading')}</PageState>}

      {!isLoading && (!orgList || orgList.length === 0) && (
        <p className="text-sm text-[var(--brand-text-muted)] py-4">{t('org.no_organizations_yet_create_one_to_group')}</p>
      )}

      {orgList?.map(org => (
        <OrgCard
          key={org.id}
          org={org}
          printerList={printerList}
          addMemberId={addMemberId}
          setAddMemberId={setAddMemberId}
          addPrinterId={addPrinterId}
          setAddPrinterId={setAddPrinterId}
          deleteOrg={deleteOrg}
          addMember={addMember}
          assignPrinter={assignPrinter}
          updateSettings={updateSettings}
          expanded={expandedSettings === org.id}
          onToggleSettings={() => setExpandedSettings(expandedSettings === org.id ? null : org.id)}
        />
      ))}
    </div>
  )
}


function OrgCard({ org, printerList, addMemberId, setAddMemberId,
  addPrinterId, setAddPrinterId, deleteOrg, addMember, assignPrinter,
  updateSettings, expanded, onToggleSettings }) {
  const { t } = useTranslation()

  const { data: candidates } = useQuery({
    queryKey: ['org-member-candidates', org.id],
    queryFn: () => orgs.memberCandidates(org.id),
    select: data => Array.isArray(data) ? data : [],
  })

  const { data: settings } = useQuery({
    queryKey: ['org-settings', org.id],
    queryFn: () => orgs.getSettings(org.id),
    enabled: expanded,
  })

  const [draft, setDraft] = useState(null)

  // Sync draft when settings load
  const activeDraft = { ...settings, ...draft }
  const set = (key, val) => setDraft(previous => ({ ...previous, [key]: val }))
  // Telegram has no address: the field holds the bot token and the chat, as `bot_token|chat_id`.
  const telegram = (activeDraft.webhook_type || 'generic') === 'telegram'
  const addressLabel = telegram ? t('org.bot_token_and_chat') : t('org.webhook_url')
  // A stored value can be kept only while it is the same kind of thing: a Telegram bot token and chat
  // stays with Telegram, an address stays with the address types.
  const storedTelegram = (settings?.webhook_type || 'generic') === 'telegram'
  const storedKept = Boolean(settings?.webhook_url_set) && storedTelegram === telegram
  const addressNeeded = Boolean(settings?.webhook_url_set) && !storedKept && !draft?.webhook_url
  const [addressAsked, setAddressAsked] = useState(false)
  const addressError = addressAsked && addressNeeded ? (telegram ? t('org.enter_the_bot_token_and_chat') : t('org.enter_the_webhook_url')) : null

  const handleSave = () => {
    if (addressNeeded) {
      setAddressAsked(true)
      return
    }
    const data = { ...activeDraft }
    // Budgets are edited separately in Quotas & Restrictions.
    delete data.budget_amount
    delete data.budget_mode
    delete data.quiet_hours_local_timezone
    delete data.webhook_url_set
    delete data.webhook_destination
    // The school reporting field displays UTC by default. Saving other settings
    // must not turn that display default into a saved organization zone.
    if (draft?.timezone === undefined) delete data.timezone
    // Keep the stored webhook address unless a new one was entered.
    if (!draft?.webhook_url) delete data.webhook_url
    updateSettings.mutate({ orgId: org.id, data, plainReason: telegram }, {
      onSuccess: () => setDraft(null),
    })
  }

  const handleRemoveWebhook = () => {
    updateSettings.mutate({ orgId: org.id, data: { webhook_url: '' } }, {
      onSuccess: () => setDraft(previous => {
        if (!previous || !('webhook_url' in previous)) return previous
        const next = { ...previous }
        delete next.webhook_url
        return Object.keys(next).length ? next : null
      }),
    })
  }

  const inputCls = "bg-[var(--brand-card-bg)] border border-[var(--brand-card-border)] rounded-md px-2 py-1.5 text-sm w-full"
  const labelCls = "text-xs text-[var(--brand-text-secondary)] mb-1"

  return (
    <div className="bg-[var(--brand-input-bg)] rounded-md p-4 mb-3 border border-[var(--brand-card-border)]">
      <div className="flex items-center justify-between mb-3">
        <div className="flex items-center gap-2">
          <Building2 size={16} className="text-[var(--brand-primary)]" />
          <span className="font-medium">{org.name}</span>
          {org.member_count != null && (
            <span className="text-xs text-[var(--brand-text-muted)]">{t('org.count_members', { count: org.member_count })}</span>
          )}
        </div>
        <div className="flex items-center gap-1">
          <Button
            variant="ghost"
            size="icon"
            icon={Settings}
            onClick={onToggleSettings}
            className={expanded ? 'text-[var(--brand-primary)] bg-[var(--brand-input-bg)]' : ''}
            aria-label={t('org.organization_settings')}
          />
          <Button
            variant="ghost"
            size="icon"
            icon={Trash2}
            onClick={() => deleteOrg.mutate(org.id)}
            className="text-[var(--brand-text-muted)] hover:text-red-400"
            aria-label={t('org.delete_organization')}
          />
        </div>
      </div>

      <div className="flex gap-2 flex-wrap">
        <div className="flex items-center gap-1.5">
          <UserPlus size={12} className="text-[var(--brand-text-secondary)]" />
          <select aria-label={t('org.add_member_to_name', { name: org.name })}
            value={addMemberId[org.id] || ''}
            onChange={(e) => setAddMemberId(p => ({ ...p, [org.id]: e.target.value }))}
            className="bg-[var(--brand-card-bg)] border border-[var(--brand-card-border)] rounded-md px-2 py-1 text-xs"
          >
            <option value="">{t('org.add_member')}</option>
            {candidates?.map(u => (
              <option key={u.id} value={u.id}>{u.username}</option>
            ))}
          </select>
          {addMemberId[org.id] && (
            <Button variant="primary" size="sm" onClick={() => { addMember.mutate({ orgId: org.id, userId: parseInt(addMemberId[org.id]) }); setAddMemberId(p => ({ ...p, [org.id]: '' })) }}>
              {t('common.add')}
            </Button>
          )}
        </div>

        <div className="flex items-center gap-1.5">
          <Printer size={12} className="text-[var(--brand-text-secondary)]" />
          <select aria-label={t('org.assign_printer_to_name', { name: org.name })}
            value={addPrinterId[org.id] || ''}
            onChange={(e) => setAddPrinterId(p => ({ ...p, [org.id]: e.target.value }))}
            className="bg-[var(--brand-card-bg)] border border-[var(--brand-card-border)] rounded-md px-2 py-1 text-xs"
          >
            <option value="">{t('org.assign_printer')}</option>
            {printerList?.map(p => (
              <option key={p.id} value={p.id}>{p.nickname || p.name}</option>
            ))}
          </select>
          {addPrinterId[org.id] && (
            <Button variant="primary" size="sm" onClick={() => { assignPrinter.mutate({ orgId: org.id, printerId: parseInt(addPrinterId[org.id]) }); setAddPrinterId(p => ({ ...p, [org.id]: '' })) }}>
              {t('org.assign')}
            </Button>
          )}
        </div>
      </div>

      {expanded && (
        <div className="mt-4 pt-4 border-t border-[var(--brand-card-border)] space-y-4">
          <fieldset>
            <legend>{t('org.school_reporting')}</legend>
            <label>{t('org.school_timezone')}<input aria-label={t('org.school_timezone')} className={inputCls} value={activeDraft.timezone || 'UTC'} onChange={e => set('timezone', e.target.value)} /></label>
            <label><input type="checkbox" checked={activeDraft.program_reports_perkins_enabled === true} onChange={e => set('program_reports_perkins_enabled', e.target.checked)} /> {t('org.enable_draft_perkins_worksheet')}</label>
            <p className={labelCls}>{t('org.field_definitions_not_yet_confirmed_disabled_by')}</p>
          </fieldset>
          {/* Default Filament */}
          <fieldset>
            <legend className="text-sm font-medium text-[var(--brand-text-secondary)] mb-2">{t('org.default_filament')}</legend>
            <div className="grid grid-cols-2 gap-3">
              <div>
                <div className={labelCls}>{t('common.type')}</div>
                <select
                  value={activeDraft.default_filament_type || ''}
                  onChange={(e) => set('default_filament_type', e.target.value || null)}
                  className={inputCls}
                >
                  <option value="">{t('common.none')}</option>
                  {FILAMENT_TYPES.map(code => <option key={code} value={code}>{materialLabel(code)}</option>)}
                </select>
              </div>
              <div>
                <div className={labelCls}>{t('spools.color')}</div>
                <input
                  type="text"
                  value={activeDraft.default_filament_color || ''}
                  onChange={(e) => set('default_filament_color', e.target.value || null)}
                  placeholder={t('org.e_g_black')}
                  className={inputCls}
                />
              </div>
            </div>
          </fieldset>

          {/* Notifications */}
          <fieldset className="min-w-0">
            <legend className="text-sm font-medium text-[var(--brand-text-secondary)] mb-2">{t('settings.notifications')}</legend>
            <div className="space-y-3">
              <label className="flex min-h-11 items-center gap-2 text-sm">
                <input
                  type="checkbox"
                  checked={activeDraft.quiet_hours_enabled || false}
                  onChange={(e) => set('quiet_hours_enabled', e.target.checked)}
                  className="rounded border-[var(--brand-card-border)]"
                />
                {t('waiting.quiet')}
              </label>
              {activeDraft.quiet_hours_enabled && (
                <div className="grid gap-3 sm:ml-6 sm:grid-cols-2">
                  <div>
                    <div className={labelCls}>{t('jobTime.start')}</div>
                    <input
                      type="time"
                      value={activeDraft.quiet_hours_start || '22:00'}
                      onChange={(e) => set('quiet_hours_start', e.target.value)}
                      className={inputCls + " min-h-11 min-w-0"}
                    />
                  </div>
                  <div>
                    <div className={labelCls}>{t('jobTime.end')}</div>
                    <input
                      type="time"
                      value={activeDraft.quiet_hours_end || '07:00'}
                      onChange={(e) => set('quiet_hours_end', e.target.value)}
                      className={inputCls + " min-h-11 min-w-0"}
                    />
                  </div>
                  <label className="flex min-h-11 items-center gap-2 sm:col-span-2"><input type="checkbox" checked={activeDraft.quiet_hours_digest_enabled ?? true}
                    onChange={e => set('quiet_hours_digest_enabled', e.target.checked)} /> {t('alertConfig.send_a_digest_when_quiet_hours_end')}</label>
                  <label className="flex min-h-11 items-center gap-2 sm:col-span-2"><input type="checkbox" checked={activeDraft.quiet_hours_critical_override ?? false}
                    onChange={e => set('quiet_hours_critical_override', e.target.checked)} /> {t('alertConfig.critical_alerts_ignore_quiet_hours')}</label>
                  <div className="sm:col-span-2">
                    <AlertQuietHoursZone
                      zone={draft?.timezone ?? settings?.quiet_hours_local_timezone ?? 'UTC'}
                      confirmed={activeDraft.quiet_hours_timezone_confirmed === true}
                      pending={activeDraft.quiet_hours_timezone_confirmed && (!settings?.quiet_hours_timezone_confirmed || draft?.timezone !== undefined)}
                      confirm={() => set('quiet_hours_timezone_confirmed', true)} />
                  </div>
                </div>
              )}
              <div className="grid grid-cols-1 gap-3 sm:grid-cols-2">
                <div className="min-w-0">
                  <div className={labelCls}>{addressLabel}</div>
                  <input
                    aria-label={addressLabel}
                    type={telegram ? 'text' : 'url'}
                    value={draft?.webhook_url ?? ''}
                    onChange={(e) => {
                      const value = e.target.value
                      setDraft(previous => {
                        const next = { ...previous }
                        if (value) next.webhook_url = value
                        else delete next.webhook_url
                        return Object.keys(next).length ? next : null
                      })
                    }}
                    placeholder={storedKept
                      ? (telegram ? t('org.leave_blank_to_keep_the_current_bot') : t('org.leave_blank_to_keep_the_current_address'))
                      : (telegram ? 'bot_token|chat_id' : 'https://...')}
                    className={inputCls + " min-w-0 truncate focus:text-clip"}
                  />
                  {addressError && <p role="alert" className="mt-1 text-xs text-red-400">{addressError}</p>}
                  {settings?.webhook_url_set && (
                    <div className="mt-1.5 flex flex-wrap items-center justify-between gap-2 text-xs text-[var(--brand-text-muted)]">
                      <span className="min-w-0 break-all">
                        {settings.webhook_destination && settings.webhook_destination !== '(stored value unreadable)'
                          ? t('org.sends_to_webhook_destination', { webhook_destination: String(settings.webhook_destination) })
                          : t('org.stored_value_unreadable')}
                      </span>
                      <Button
                        type="button"
                        variant="ghost"
                        size="sm"
                        disabled={updateSettings.isPending}
                        onClick={handleRemoveWebhook}
                        className="shrink-0"
                      >
                        {t('common.remove')}
                      </Button>
                    </div>
                  )}
                </div>
                <div className="min-w-0">
                  <div className={labelCls}>{t('org.webhook_type')}</div>
                  <select
                    aria-label={t('org.webhook_type')}
                    value={activeDraft.webhook_type || 'generic'}
                    onChange={(e) => set('webhook_type', e.target.value)}
                    className={inputCls}
                  >
                    {WEBHOOK_TYPES.map(type => <option key={type} value={type}>{type === 'generic' && t.locale !== 'en' ? `${t('org.generic')} (${type})` : type}</option>)}
                  </select>
                </div>
              </div>
            </div>
          </fieldset>

          {/* Branding */}
          <fieldset>
            <legend className="text-sm font-medium text-[var(--brand-text-secondary)] mb-2">{t('nav.branding')}</legend>
            <div className="grid grid-cols-2 gap-3">
              <div>
                <div className={labelCls}>{t('org.app_name')}</div>
                <input
                  type="text"
                  value={activeDraft.branding_app_name || ''}
                  onChange={(e) => set('branding_app_name', e.target.value || null)}
                  placeholder={t('org.override_app_name')}
                  className={inputCls}
                />
              </div>
              <div>
                <div className={labelCls}>{t('org.logo_url')}</div>
                <input
                  type="url"
                  value={activeDraft.branding_logo_url || ''}
                  onChange={(e) => set('branding_logo_url', e.target.value || null)}
                  placeholder="https://..."
                  className={inputCls}
                />
              </div>
            </div>
          </fieldset>

          <Button variant="primary" size="sm" icon={Save} loading={updateSettings.isPending} onClick={handleSave}>
            {updateSettings.isPending ? t('jobForm.saving') : t('org.save_settings')}
          </Button>
        </div>
      )}
    </div>
  )
}
