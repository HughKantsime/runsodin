import { useEffect, useState } from 'react'
import { useQuery } from '@tanstack/react-query'
import { Radio } from 'lucide-react'
import { mqttBroker, type MqttBrokerConfig } from '../../api/system'
import { useTranslation } from '../../contexts/I18nContext'
import { useLicense } from '../../LicenseContext'
import RequiresLicense from '../shared/RequiresLicense'
import { Button, Input, Switch } from '../ui'

const mask = '••••••••'
// Translate the broker test's fixed responses without rendering arbitrary error text.
type Outcome = '' | 'saved' | 'save_failed' | 'ok' | 'connect' | 'no_answer' | 'refused' | 'publish' | 'timeout' | 'unavailable' | 'failed'
const failures = new Map<string, Outcome>([
  ['MQTT connection could not be established', 'connect'],
  ['MQTT broker did not answer', 'no_answer'],
  ['MQTT broker refused the connection', 'refused'],
  ['MQTT test publication failed', 'publish'],
  ['MQTT test publication timed out', 'timeout'],
  ['MQTT republish module not available', 'unavailable'],
])

export default function MqttBrokerSettings() {
  const { t } = useTranslation()
  const query = useQuery({
    queryKey: ['mqtt-broker'], queryFn: mqttBroker.get, retry: false, staleTime: Infinity, gcTime: 0,
  })
  useEffect(() => {
    if (window.location.hash === '#settings-mqtt') document.getElementById('settings-mqtt')?.scrollIntoView?.()
  }, [query.isPending])

  return (
    <section aria-labelledby="settings-mqtt" className="bg-[var(--brand-card-bg)] rounded-md border border-[var(--brand-card-border)] p-4 md:p-6 mb-4 md:mb-6 [overflow-wrap:anywhere]">
      <h2 id="settings-mqtt" className="flex items-center gap-2 text-lg md:text-xl font-display font-semibold scroll-mt-4">
        <Radio size={18} className="text-[var(--brand-primary)]" />{t('mqtt.title')}
      </h2>
      <p className="text-sm text-[var(--brand-text-secondary)] mt-1 mb-4">{t('mqtt.uses')}</p>
      {query.isPending ? <p>{t('common.loading')}</p> : query.isError || typeof query.data?.host !== 'string' ? (
        <div className="flex flex-wrap items-center gap-2">
          <p role="alert">{t('mqtt.load_failed')}</p>
          <Button variant="secondary" onClick={() => query.refetch()}>{t('common.retry')}</Button>
        </div>
      ) : <BrokerForm initial={query.data} />}
    </section>
  )
}

function BrokerForm({ initial }: { initial: MqttBrokerConfig }) {
  const { t } = useTranslation()
  const license = useLicense()
  const events = license.hasFeature('mqtt_republish')
  const { password: stored, ...connection } = initial
  const [saved, setSaved] = useState(connection)
  const [draft, setDraft] = useState({ ...connection, port: String(connection.port) })
  const [hasPassword, setHasPassword] = useState(Boolean(stored))
  const [action, setAction] = useState<'keep' | 'change' | 'remove'>('keep')
  const [password, setPassword] = useState('')
  const [testPassword, setTestPassword] = useState('')
  const [pending, setPending] = useState<'save' | 'test' | null>(null)
  const [outcome, setOutcome] = useState<Outcome>('')

  // Literal keys, so the translation checks can see each one is used.
  const outcomeText: Record<Exclude<Outcome, ''>, string> = {
    saved: t('general.settings_saved'), save_failed: t('library.save_failed'), ok: t('general.connection_successful'),
    connect: t('mqtt.connect_failed'), no_answer: t('mqtt.no_answer'), refused: t('mqtt.refused'),
    publish: t('mqtt.publish_failed'), timeout: t('mqtt.timeout'), unavailable: t('mqtt.unavailable'),
    failed: t('mqtt.test_failed'),
  }

  const values = {
    ...draft, port: Number(draft.port), host: draft.host.trim(),
    username: draft.username.trim(), topic_prefix: draft.topic_prefix.trim(),
  }
  const badPort = !/^\d+$/.test(draft.port) || values.port < 1 || values.port > 65535
  const badPassword = password === mask || (action === 'change' && !password)
  const changes: Partial<MqttBrokerConfig> = Object.fromEntries(
    Object.entries(values).filter(([key, value]) => value !== saved[key as keyof typeof saved])
  )
  if (action === 'remove') changes.password = ''
  else if (password && !badPassword) changes.password = password
  const dirty = Object.keys(changes).length > 0 || action !== 'keep' || badPassword
  const prefix = values.topic_prefix.replace(/\/+$/, '')
  const needsPassword = hasPassword && Boolean(saved.username)
  const canTest = !dirty && !!saved.host.trim() && !badPort && (!needsPassword || (!!testPassword && testPassword !== mask))

  function update(patch: Partial<typeof draft>) {
    setDraft({ ...draft, ...patch })
    setOutcome('')
    setTestPassword('')
  }

  function passwordAction(next: typeof action) {
    setAction(next)
    setPassword('')
    setOutcome('')
    setTestPassword('')
  }

  async function save() {
    setPending('save')
    setOutcome('')
    try {
      const result = await mqttBroker.save(changes)
      if (result.status !== 'ok') {
        setOutcome('save_failed')
        return
      }
      setSaved(values)
      setDraft({ ...values, port: draft.port })
      if (changes.password !== undefined) setHasPassword(Boolean(changes.password))
      passwordAction('keep')
      setOutcome('saved')
    } catch {
      setOutcome('save_failed')
    } finally {
      setPending(null)
    }
  }

  // The test route never looks up a saved password. A test-only entry never goes into a PUT.
  async function test() {
    setPending('test')
    setOutcome('')
    setTestPassword('')
    const { host, port, username, use_tls, topic_prefix } = saved
    try {
      const result = await mqttBroker.test({ host, port, username, use_tls, topic_prefix, ...(needsPassword && { password: testPassword }) })
      setOutcome(result.success ? 'ok' : failures.get(result.message) ?? 'failed')
    } catch (error) {
      setOutcome(failures.get(error instanceof Error ? error.message : '') ?? 'failed')
    } finally {
      setPending(null)
    }
  }

  return (
    <fieldset disabled={!!pending} className="min-w-0 space-y-4 text-sm">
      <div className="grid grid-cols-1 sm:grid-cols-2 gap-3">
        <Input label={t('mqtt.host')} value={draft.host} onChange={e => update({ host: e.target.value })} />
        <Input label={t('notify.port')} type="number" min={1} max={65535} value={draft.port}
          onChange={e => update({ port: e.target.value })} error={badPort ? t('mqtt.port_error') : undefined} />
        <Input label={t('login.username')} autoComplete="off" value={draft.username} onChange={e => update({ username: e.target.value })} />
        {hasPassword && action !== 'change' ? (
          <div className="flex flex-wrap gap-2 items-center self-end">
            {action === 'remove' ? <>
              <span>{t('mqtt.removing')}</span>
              <Button size="sm" variant="secondary" onClick={() => passwordAction('keep')}>{t('piece.undo')}</Button>
            </> : <>
              <span>{t('mqtt.saved')}</span>
              <Button size="sm" variant="secondary" onClick={() => passwordAction('change')}>{t('outcome.change')}</Button>
              <Button size="sm" variant="danger" onClick={() => passwordAction('remove')}>{t('common.remove')}</Button>
            </>}
          </div>
        ) : (
          <div>
            <Input label={t('login.password')} type="password" autoComplete="new-password" value={password}
              error={password === mask ? t('mqtt.password_error') : undefined}
              onChange={e => { setPassword(e.target.value); setOutcome('') }} />
            {hasPassword && <Button size="sm" variant="ghost" onClick={() => passwordAction('keep')}>{t('common.cancel')}</Button>}
          </div>
        )}
        <Input label={t('mqtt.prefix')} value={draft.topic_prefix} onChange={e => update({ topic_prefix: e.target.value })} />
        <Switch role="switch" label={t('mqtt.tls')} checked={draft.use_tls} disabled={license.loading}
          onChange={e => update({ use_tls: e.target.checked })} />
      </div>
      {/* One backend flag enables plug commands and, on Enterprise, event publishing together. */}
      <Switch role="switch" label={license.loading ? t('mqtt.title') : events ? t('mqtt.both') : t('mqtt.plugs')} checked={draft.enabled}
        disabled={license.loading} onChange={e => update({ enabled: e.target.checked })} />
      {!events && <>
        <Switch role="switch" label={t('mqtt.publish')} checked={false} disabled />
        {!license.loading && <RequiresLicense tier={t('license.enterprise')} what={t('mqtt.events')} />}
      </>}
      <div className="text-xs text-[var(--brand-text-secondary)]">
        <p>{t('mqtt.topics')}</p>
        <ul className="mt-1 grid grid-cols-1 sm:grid-cols-2 gap-1 font-mono">
          {['{printer}/status', '{printer}/job', 'alerts', 'test'].map(suffix => <li key={suffix}>{prefix}/{suffix}</li>)}
        </ul>
      </div>
      {dirty ? <p>{t('mqtt.save_first')}</p> : !saved.host.trim() ? <p>{t('mqtt.host_first')}</p> : needsPassword && (
        <div>
          <Input label={t('mqtt.test_password')} type="password" autoComplete="off" value={testPassword}
            aria-describedby="mqtt-test-help" error={testPassword === mask ? t('mqtt.password_error') : undefined}
            onChange={e => { setTestPassword(e.target.value); setOutcome('') }} />
          <p id="mqtt-test-help" className="mt-1 text-xs text-[var(--brand-text-secondary)]">{t('mqtt.test_help')}</p>
        </div>
      )}
      <div className="flex flex-wrap gap-2">
        <Button disabled={!dirty || badPort || badPassword} onClick={save}>{pending === 'save' ? t('common.saving') : t('common.save')}</Button>
        <Button variant="secondary" disabled={!canTest} onClick={test}>{pending === 'test' ? t('setupPrinter.testing') : t('mqtt.test')}</Button>
      </div>
      <p role="status">
        {outcome && outcomeText[outcome]}
        {outcome === 'ok' && !saved.enabled && <span className="block">{t('mqtt.test_disabled')}</span>}
      </p>
    </fieldset>
  )
}
