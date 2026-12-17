import { useTranslation } from '../../contexts/I18nContext'
import { useEffect, useState } from 'react'
import { roster, type RosterConnection } from '../../api/roster'

export default function RosterSettings() {
  const { t } = useTranslation()
  const classRole = (code: string) => {
    if (t.locale === 'en') return code
    switch (code) {
      case 'manager': return `${t('roster.manager')} (${code})`
      case 'student': return `${t('roster.student')} (${code})`
      default: return code
    }
  }
  const skipReasons: Record<string, string> = {
    roster_erased_subject: t('roster.previously_erased_account'),
    roster_email_missing_or_invalid: t('roster.missing_or_invalid_email_address'),
    roster_domain_refused: t('roster.email_domain_is_not_allowed'),
    roster_role_unmatched: t('roster.no_matching_class_role'),
    roster_link_declined: t('roster.existing_account_link_declined'),
  }
  const common = [['client_id', t('shopify.client_id')], ['public_origin', t('roster.odin_public_https_origin')], ['allowed_domains', t('roster.allowed_email_domains_comma_separated')]]
  const google = [['client_secret', t('roster.google_oauth_client_secret')]]
  const canvas = [['issuer', t('roster.canvas_issuer')], ['deployment_id', t('roster.deployment_id')], ['authorization_url', t('roster.oidc_authorization_url')],
    ['token_url', t('roster.oauth_token_url')], ['jwks_url', t('roster.canvas_public_jwks_url')], ['api_origin', t('roster.canvas_api_https_origin')],
    ['key_id', t('roster.tool_key_id')], ['private_key', t('roster.tool_rsa_private_key_pem')]]
  const skipReason = (reason: string) => Object.prototype.hasOwnProperty.call(skipReasons, reason) ? skipReasons[reason] : t('roster.roster_entry_unavailable')
  const [connections, setConnections] = useState<RosterConnection[]>([])
  const [provider, setProvider] = useState<'google' | 'canvas'>('google')
  const [config, setConfig] = useState<Record<string, string>>({})
  const [enabled, setEnabled] = useState(false)
  const [busy, setBusy] = useState(false)
  const [message, setMessage] = useState('')
  const [error, setError] = useState('')
  const [courses, setCourses] = useState<{ id: string; title: string }[]>([])
  const [course, setCourse] = useState('')
  const [preview, setPreview] = useState<any>(null)
  const [decisions, setDecisions] = useState<Record<string, 'confirm' | 'decline'>>({})
  useEffect(() => { setDecisions({}) }, [preview])
  const connection = connections.find(c => c.provider === provider)
  useEffect(() => { roster.settings().then(r => setConnections(r.items)).catch(e => setError(e.message)) }, [])
  useEffect(() => {
    setConfig(Object.fromEntries(Object.entries(connection?.config || {}).map(([k, v]) => [k, Array.isArray(v) ? v.join(', ') : v])))
    setEnabled(connection?.enabled || false); setPreview(null); setCourses([]); setCourse('')
  }, [connection, provider])
  async function run(action: () => Promise<void>) {
    setBusy(true); setError(''); setMessage('')
    try { await action() } catch (e: any) { setError(e.message || t('roster.roster_operation_failed')) } finally { setBusy(false) }
  }
  const fields = [...common, ...(provider === 'google' ? google : canvas)]
  const base = connection ? `${connection.config.public_origin}/api/auth/classroom/${connection.id}` : ''
  return <section className="mt-6 space-y-4" aria-label={t('roster.roster_sync_and_classroom_sign_in')}>
    <h2 className="text-lg font-semibold">{t('roster.roster_sync_and_classroom_sign_in')}</h2>
    <p>{t('roster.disabled_until_a_school_administrator_configures_and')}</p>
    {error && <p role="alert">{error}</p>}{message && <p role="status">{message}</p>}
    <label>{t('roster.provider')} <select aria-label={t('roster.roster_provider')} value={provider} disabled={busy} onChange={e => setProvider(e.target.value as 'google' | 'canvas')}>
      <option value="google">Google Classroom</option><option value="canvas">Canvas LTI 1.3</option>
    </select></label>
    <form className="space-y-3" onSubmit={e => { e.preventDefault(); run(async () => {
      const values: Record<string, unknown> = { ...config, allowed_domains: (config.allowed_domains || '').split(',').map(v => v.trim().toLowerCase()).filter(Boolean) }
      for (const key of ['client_secret', 'private_key']) if (!values[key]) delete values[key]
      const saved = await roster.save({ provider, enabled, revision: connection?.revision || 0, config: values })
      setConnections(old => [...old.filter(c => c.provider !== provider), saved]); setPreview(null)
      setMessage(t('roster.settings_saved_authorization_is_retained_unless_provider'))
    }) }}>
      {fields.map(([key, label]) => <label key={key} className="block">{label}
        {key === 'private_key' ? <textarea aria-label={label} value={config[key] || ''} autoComplete="off" rows={4}
          className="block w-full bg-[var(--brand-input-bg)] border rounded p-2" onChange={e => setConfig({ ...config, [key]: e.target.value })} /> :
          <input aria-label={label} type={key === 'client_secret' ? 'password' : 'text'} autoComplete="off" value={config[key] || ''}
            className="block w-full bg-[var(--brand-input-bg)] border rounded p-2" onChange={e => setConfig({ ...config, [key]: e.target.value })} />}
      </label>)}
      <p>{t('roster.leave_a_saved_secret_blank_to_retain')}</p>
      <label className="block"><input type="checkbox" checked={enabled} onChange={e => setEnabled(e.target.checked)} /> {t('roster.enable_roster_sync_and_classroom_sign_in')}</label>
      <button disabled={busy} type="submit" className="border rounded p-2">{t('roster.save_roster_settings')}</button>
    </form>
    {connection && <div className="space-y-3 break-all">
      <p>{t('roster.status_status', { status: connection.enabled ? t('cameraView.enabled') : t('cameraView.disabled') })} · {connection.connected ? t('roster.provider_authorized') : t('roster.provider_authorization_required')}</p>
      {provider === 'google' ? <>
        <p>{t('roster.register_this_oauth_callback')} <code>{base}/callback</code></p>
        <p>{t('roster.student_sign_in')} <a className="underline" href={`${base}/login`}>{base}/login</a></p>
        <button disabled={busy || !connection.enabled} className="border rounded p-2" onClick={() => run(async () => {
          const r = await roster.connect(connection.id); window.location.assign(r.authorization_url)
        })}>{t('roster.connect_google_classroom')}</button>
      </> : <>
        <p>{t('roster.register_the_school_s_canvas_developer_key')}</p>
        <p>{t('roster.oidc_initiation')} <code>{base}/login</code></p><p>{t('roster.redirect_target_link')} <code>{base}/launch</code></p>
        <p>{t('roster.tool_jwks')} <code>{base}/jwks</code></p>
        <p>{t('roster.a_signed_canvas_launch_makes_its_course')}</p>
      </>}
      <button disabled={busy || !connection.enabled} className="border rounded p-2" onClick={() => run(async () => {
        setPreview(null); const r = await roster.courses(connection.id); setCourses(r.items); setCourse(r.items[0]?.id || '')
        if (!r.items.length) setMessage(t('roster.no_courses_available_connect_google_or_launch'))
      })}>{t('roster.load_provider_courses')}</button>
      {courses.length > 0 && <div><label>{t('roster.course')} <select value={course} onChange={e => { setCourse(e.target.value); setPreview(null) }}>
        {courses.map(c => <option value={c.id} key={c.id}>{c.title}</option>)}
      </select></label> <button disabled={busy} className="border rounded p-2" onClick={() => run(async () => {
        setPreview(null); setPreview(await roster.preview(connection.id, course))
      })}>{t('roster.dry_run_roster_import')}</button></div>}
      {preview && <div className="border rounded p-3 space-y-2">
        <h3>{preview.course.title}</h3>
        <p>{t('roster.create_accounts_add_change_add_revoke_remove', {
          accounts: t('roster.count_accounts', { count: preview.create_users }),
          add: t('roster.count_memberships', { count: preview.add_memberships.length }),
          remove: t('roster.count_memberships', { count: preview.revoke_memberships.length }),
        })}</p>
        <p>{preview.class_id ? t('roster.update_existing_class') : t('roster.create_a_new_class_and_dedicated_cost')} {t('roster.history_is_retained_preview_expires_in_10')}</p>
        <ul>{preview.add_memberships.map((m: any) => <li key={m.subject + m.role}>{t('roster.add_email_as_role', { email: m.email, role: classRole(m.role) })}</li>)}
          {preview.revoke_memberships.map((m: any) => <li key={m.user_id + m.role}>{t('roster.revoke_user_user_role', { user: m.user_id, role: classRole(m.role) })}</li>)}</ul>
        {(preview.account_links || []).map((link: any) => <div key={link.subject}>
          <p>{link.label} · {t('roster.odin_username_user_provider_email_email_class', { user: link.username, email: link.email, roles: t.locale === 'en' ? (link.roles || []).join(', ') : new Intl.ListFormat(t.locale).format((link.roles || []).map(classRole)) })}</p>
          <label>{t('roster.link_decision_for_username', { username: link.username })}
            <select aria-label={t('roster.link_decision_for_username', { username: link.username })} value={decisions[link.subject] || ''} disabled={busy}
              onChange={e => setDecisions(old => ({ ...old, [link.subject]: e.target.value as 'confirm' | 'decline' }))}>
              <option value="">{t('roster.choose_confirm_or_decline')}</option><option value="confirm">{t('roster.confirm_link')}</option><option value="decline">{t('roster.decline_and_skip')}</option>
            </select>
          </label>
          {decisions[link.subject] === 'decline' && <p>{t('roster.skipped_email_existing_account_link_declined', { email: link.email })}</p>}
        </div>)}
        {(preview.skipped || []).length > 0 && <div><p>{t('roster.skipped_count_roster_entries', { count: preview.skipped.length })}</p>
          <p>{t('roster.clearing_an_erased_account_suppression_allows_that')}</p>
          <ul>{preview.skipped.map((item: any, index: number) => <li key={index}>
            {skipReason(item.reason)}
            {item.reason === 'roster_erased_subject' && item.clear_handle && <button disabled={busy}
              className="border rounded p-2 ml-2" aria-label={t('roster.clear_suppression_for_skipped_entry_value', { value: index + 1 })}
              onClick={() => run(async () => {
                await roster.clearTombstone(connection.id, preview.preview_token, item.clear_handle)
                setPreview(null); setMessage(t('roster.erasure_suppression_cleared_run_a_new_dry'))
              })}>{t('roster.clear_suppression')}</button>}
          </li>)}</ul></div>}
        <button disabled={busy || (preview.account_links || []).some((link: any) => !decisions[link.subject])} className="border rounded p-2" onClick={() => run(async () => {
          const links = (preview.account_links || []).map(({ subject, user_id, mode }: any) => ({ subject, user_id, mode, decision: decisions[subject] }))
          const result = await roster.apply(connection.id, preview.preview_token, links)
          setPreview(null); setMessage(t('roster.roster_imported_the_class_is_available_in') +
              (result.skipped?.length ? t('roster.skipped_count_reasons', { count: result.skipped.length, reasons: result.skipped.map(item => skipReason(item.reason)).join('; ') }) : ''))
        })}>{t('roster.confirm_reviewed_import')}</button>
      </div>}
    </div>}
  </section>
}
