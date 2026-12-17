import { english, type Translate } from '../i18n/translate'

// One plain sentence per audit row. Only named fields are read. Never include
// setting values other than retention or dump details into a sentence.
export interface AuditContext {
  entityId?: number | null
  printerName?: (id: number) => string | undefined
  t?: Translate
}

type Details = Record<string, unknown>
type Writer = (d: Details, who: string, ctx: AuditContext, raw: unknown, t: Translate) => string
const text = (value: unknown): string | null =>
  typeof value === 'string' && value.trim() ? value.trim() : typeof value === 'number' ? String(value) : null
const withNames = (sentence: string, value: unknown) => {
  const names = Array.isArray(value) ? value.filter(v => typeof v === 'string' && v).join(', ') : ''
  return names ? `${sentence}: ${names}` : sentence
}

function thing(t: Translate, type: 'user' | 'printer' | 'job' | 'backup' | 'profile' | 'project' | 'token' | 'file' | 'timelapse', id: unknown) {
  const name = text(id)
  switch (type) {
    case 'user': return name ? `${t('auditEvent.user')} ${name}` : t('auditEvent.any_user')
    case 'printer': return name ? `${t('auditEvent.printer')} ${name}` : t('auditEvent.any_printer')
    case 'job': return name ? `${t('auditEvent.job')} ${name}` : t('auditEvent.any_job')
    case 'backup': return name ? `${t('auditEvent.backup')} ${name}` : t('auditEvent.any_backup')
    case 'profile': return name ? `${t('auditEvent.profile')} ${name}` : t('auditEvent.any_profile')
    case 'project': return name ? `${t('auditEvent.project')} ${name}` : t('auditEvent.any_project')
    case 'token': return name ? `${t('auditEvent.token')} ${name}` : t('auditEvent.any_token')
    case 'file': return name ? `${t('auditEvent.file')} ${name}` : t('auditEvent.any_file')
    case 'timelapse': return name ? `${t('auditEvent.timelapse')} ${name}` : t('auditEvent.any_timelapse')
  }
}

const printer = (id: unknown, ctx: AuditContext, t: Translate) =>
  (typeof id === 'number' && ctx.printerName?.(id)) || thing(t, 'printer', id)
const between = (raw: unknown, pattern: RegExp) => (typeof raw === 'string' ? pattern.exec(raw)?.[1] ?? null : null)
const account = (name: string | null, t: Translate) =>
  !name ? t('auditEvent.unknown') : name === '[deleted]' ? t('auditEvent.deleted') : name

function exportName(value: unknown, t: Translate) {
  switch (String(value)) {
    case 'jobs': return t('auditEvent.jobs')
    case 'spools': return t('auditEvent.spools')
    case 'models': return t('auditEvent.models')
    case 'filament-usage': return t('auditEvent.usage')
    case 'audit-logs': return t('auditEvent.audit')
    case 'audit-jsonl': return t('auditEvent.signed')
    case 'archive-print-log': return t('auditEvent.print')
    default: return text(value) ? `"${text(value)}"` : t('auditEvent.data')
  }
}

function license(d: Details, t: Translate) {
  const tier = text(d.tier)
  const article = tier && t.locale === 'en' ? (/^[aeiou]/i.test(tier) ? 'an ' : 'a ') : ''
  const license = tier ? t('auditEvent.tier', { tier: article + tier }) : t('auditEvent.license')
  const name = text(d.licensee)
  return name ? t('auditEvent.licensee', { license, name }) : license
}

function job(d: Details, ctx: AuditContext, t: Translate) {
  const name = text(d.item_name)
  return thing(t, 'job', ctx.entityId) + (name ? ` (${name})` : '')
}

export const SENTENCES: Record<string, Writer> = {
  'auth.login': (d, actor, _ctx, _raw, t) => {
    const who = actor === 'Someone' ? text(d.username) ?? t('auditEvent.someone') : actor
    return d.method === 'oidc' ? t('auditEvent.sso', { who }) : t('auditEvent.login', { who })
  },
  'auth.login_failed': (d, _who, _ctx, _raw, t) => {
    const target = account(text(d.username), t)
    return d.method === 'oidc' ? t('auditEvent.failed_sso', { target }) : t('auditEvent.failed', { target })
  },
  'auth.logout': (d, who, _ctx, _raw, t) =>
    t('auditEvent.logout', { who: who === 'Someone' ? text(d.username) ?? t('auditEvent.someone') : who }),
  login_success: (_d, _who, _ctx, raw, t) =>
    t('auditEvent.accepted', { target: account(between(raw, /^Login: (.+?)(?: from .*)?$/), t) }),
  login_failed: (_d, _who, _ctx, raw, t) =>
    t('auditEvent.failed', { target: account(between(raw, /^Failed login: (.+?)(?: from .*)?$/), t) }),
  mfa_enabled: (_d, who, _ctx, _raw, t) => t('auditEvent.mfa_on', { who }),
  mfa_disabled: (_d, who, _ctx, _raw, t) => t('auditEvent.mfa_off', { who }),
  mfa_disabled_admin: (_d, who, ctx, _raw, t) => t('auditEvent.mfa_admin', { who, target: thing(t, 'user', ctx.entityId) }),
  session_revoked_admin: (_d, who, _ctx, raw, t) => t('auditEvent.revoked', { who, target: thing(t, 'user', between(raw, /user_id=(\d+)/)) }),

  print_file_uploaded: (d, who, ctx, _raw, t) => {
    const target = thing(t, 'file', ctx.entityId)
    return d.target_printer_id != null
      ? t('auditEvent.upload_target', { who, target, printer: printer(d.target_printer_id, ctx, t) })
      : t('auditEvent.upload', { who, target })
  },
  'print_file.downloaded': (d, who, ctx, _raw, t) => {
    const target = thing(t, 'file', ctx.entityId)
    const sentence = d.what === 'mesh' ? t('auditEvent.mesh', { who, target })
      : d.what === 'model' ? t('auditEvent.model', { who, target })
      : d.what === 'plate_thumbnail' ? t('auditEvent.picture', { who, target })
      : t('auditEvent.download', { who, target })
    return sentence.replace(/\s+/g, ' ')
  },
  'export.downloaded': (d, who, _ctx, _raw, t) => t('auditEvent.export', { who, target: exportName(d.export, t) }),
  'backup.downloaded': (d, who, _ctx, _raw, t) => t('auditEvent.download', { who, target: thing(t, 'backup', d.filename) }),
  'backup_created': (d, who, _ctx, _raw, t) => t('auditEvent.create', { who, target: thing(t, 'backup', d.filename) }),
  'backup_deleted': (d, who, _ctx, _raw, t) => t('auditEvent.delete', { who, target: thing(t, 'backup', d.filename) }),
  'timelapse.downloaded': (_d, who, ctx, _raw, t) => t('auditEvent.download', { who, target: thing(t, 'timelapse', ctx.entityId) }),
  'timelapse.viewed': (_d, who, ctx, _raw, t) => t('auditEvent.watch', { who, target: thing(t, 'timelapse', ctx.entityId) }),
  'profile.exported': (_d, who, ctx, _raw, t) => t('auditEvent.export', { who, target: thing(t, 'profile', ctx.entityId) }),
  'project.exported': (_d, who, ctx, _raw, t) => t('auditEvent.export', { who, target: thing(t, 'project', ctx.entityId) }),
  'job.cancelled': (_d, who, ctx, _raw, t) => t('auditEvent.cancel', { who, target: thing(t, 'job', ctx.entityId) }),
  'job.approved': (_d, who, ctx, _raw, t) => t('auditEvent.approve', { who, target: thing(t, 'job', ctx.entityId) }),
  'camera.viewed': (_d, who, ctx, _raw, t) => t('auditEvent.camera', { who, target: printer(ctx.entityId, ctx, t) }),
  'job.created': (d, who, ctx, _raw, t) => {
    const target = job(d, ctx, t)
    return d.status === 'submitted' ? t('auditEvent.submit', { who, target }) : t('auditEvent.create', { who, target })
  },
  'job.dispatched': (d, who, ctx, _raw, t) => t('auditEvent.sent', {
    who: d.trigger === 'scheduler' ? t('auditEvent.scheduler') : who,
    target: thing(t, 'job', ctx.entityId), printer: printer(d.printer_id, ctx, t),
  }),
  'job.dispatch_requested': (d, who, ctx, _raw, t) => t('auditEvent.requested', {
    who: d.trigger === 'scheduler' ? t('auditEvent.scheduler') : who,
    target: thing(t, 'job', ctx.entityId), printer: printer(d.printer_id, ctx, t),
  }),
  'job.rejected': (d, who, ctx, _raw, t) =>
    withNames(t('auditEvent.reject', { who, target: thing(t, 'job', ctx.entityId) }), [text(d.reason)]),
  'job.deleted': (d, who, ctx, _raw, t) => t('auditEvent.delete', { who, target: job(d, ctx, t) }),
  'printer.created': (d, who, ctx, _raw, t) => t('auditEvent.add', { who, target: thing(t, 'printer', text(d.name) ?? ctx.entityId) }),
  'printer.updated': (d, who, ctx, _raw, t) => withNames(t('auditEvent.edit', { who, target: printer(ctx.entityId, ctx, t) }), d.fields),
  'printer.deleted': (d, who, ctx, _raw, t) => t('auditEvent.remove', { who, target: thing(t, 'printer', text(d.name) ?? ctx.entityId) }),

  'config.updated': (d, who, _ctx, _raw, t) => withNames(t('auditEvent.settings', { who }), d.keys),
  'branding.updated': (d, who, _ctx, _raw, t) => withNames(t('auditEvent.branding', { who }), d.fields),
  oidc_group_other_organization: (_d, _who, ctx, _raw, t) => t('auditEvent.different_org', { target: thing(t, 'user', ctx.entityId) }),
  oidc_config_updated: (d, who, _ctx, _raw, t) => withNames(t('auditEvent.oidc', { who }), d.fields),
  smtp_config_updated: (_d, who, _ctx, _raw, t) => t('auditEvent.smtp', { who }),
  ip_allowlist_updated: (_d, who, _ctx, _raw, t) => t('auditEvent.allow', { who }),
  permissions_updated: (_d, who, _ctx, _raw, t) => t('auditEvent.permissions', { who }),
  education_mode_toggled: (_d, who, _ctx, raw, t) =>
    /enabled/.test(String(raw)) ? t('auditEvent.education_on', { who }) : t('auditEvent.education_off', { who }),
  retention_updated: (_d, who, _ctx, raw, t) => {
    const target = between(raw, /^Retention config: ([\s\S]+)$/)
    return target ? t('auditEvent.policy', { who, target }) : t('auditEvent.retention', { who })
  },

  'user.created': (d, who, ctx, _raw, t) => {
    const target = thing(t, 'user', text(d.username) ?? ctx.entityId)
    const role = text(d.role)
    return role ? t('auditEvent.create_role', { who, target, role }) : t('auditEvent.create', { who, target })
  },
  'user.deleted': (d, who, ctx, _raw, t) => t('auditEvent.delete', { who, target: thing(t, 'user', text(d.deleted_username) ?? ctx.entityId) }),
  'user.role_changed': (d, who, ctx, _raw, t) => {
    const target = thing(t, 'user', ctx.entityId)
    const role = text(d.new_role)
    if (d.method === 'oidc') return t('auditEvent.sync_role', { target, old: String(text(d.old_role)), role: String(role) })
    return role ? t('auditEvent.assign', { who, target, role }) : t('auditEvent.change_role', { who, target })
  },
  'user.password_changed': (_d, who, ctx, _raw, t) => t('auditEvent.password', { who, target: thing(t, 'user', ctx.entityId) }),
  'user.password_reset': (_d, _who, ctx, _raw, t) => t('auditEvent.reset', { target: thing(t, 'user', ctx.entityId) }),
  api_token_created: (_d, who, ctx, raw, t) =>
    t('auditEvent.create', { who, target: thing(t, 'token', text(between(raw, /^Token '(.*)' created$/)) ?? ctx.entityId) }),
  api_token_revoked: (_d, who, ctx, raw, t) =>
    t('auditEvent.revoke', { who, target: thing(t, 'token', text(between(raw, /^Token '(.*)' revoked$/)) ?? ctx.entityId) }),

  'license.uploaded': (d, who, _ctx, _raw, t) => t('auditEvent.install', { who, target: license(d, t) }),
  'license.activated': (d, who, _ctx, _raw, t) => t('auditEvent.activate', { who, target: license(d, t) }),
  'license.reactivated': (d, who, _ctx, _raw, t) => t('auditEvent.reactivate', { who, target: license(d, t) }),
  'license.removed': (_d, who, _ctx, _raw, t) => t('auditEvent.uninstall', { who }),
  'license.unactivated': (_d, who, _ctx, _raw, t) => t('auditEvent.deactivate', { who }),
}

/** The sentence for a known action, or null: the caller then shows the raw row. */
export function auditSentence(action: unknown, details: unknown, actor?: string | null, ctx: AuditContext = {}): string | null {
  if (typeof action !== 'string' || !Object.prototype.hasOwnProperty.call(SENTENCES, action)) return null
  const fields = details && typeof details === 'object' && !Array.isArray(details) ? (details as Details) : {}
  try {
    const t = ctx.t ?? english
    const fallback = action === 'auth.login' || action === 'auth.logout' ? 'Someone' : t('auditEvent.someone')
    return SENTENCES[action](fields, actor?.trim() || fallback, ctx, details, t)
  } catch {
    return null
  }
}
