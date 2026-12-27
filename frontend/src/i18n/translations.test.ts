import '../test/preloadLocales'
import ts from 'typescript'
import { expect, it } from 'vitest'
import { translator } from './translate'
import { badgeText, causeText, refusalText } from './accountingCause'
import badges from '../../../tests/fixtures/accounting_badges.json'
import refusals from '../../../tests/fixtures/filament_refusals.json'
import causes from '../../../tests/fixtures/accounting_causes.json'
import { shippingStateLabel, conflictStateLabel, purchaseRowLabel, finishStockLabel } from '../components/orders/orderValues'
import { bulkActionLabel, recipeStateLabel, maintenanceStateLabel, healthLabel, timelineEventLabel } from '../components/jobs/jobUtils'
import { waitingLine } from '../components/jobs/waitingLine'
import { displayName } from '../utils/displayName'
import { alertMessage } from '../utils/alertMessage'
import { stageLabel } from '../utils/printStage'
import stages from '../utils/printStages.json'
import type { Alert } from '../types/notification'
import { durationLabel, getShortName, slotFullName } from '../utils/shared'
import en from './en.json'
import de from './de.json'
import es from './es.json'
import itCatalog from './it.json'
import ja from './ja.json'

const catalogs = { en, de, es, it: itCatalog, ja }
const keys = Object.keys(en)
const plural = /_(one|other|many)$/
const placeholders = (message: string) => message.match(/\{\w+\}/g)?.sort() ?? []

// Capture dynamic translation calls for the usage check below.
const keyOnly = Object.assign((key: string) => key, { locale: 'en' as const })
const stageKeys = stages.map(stage => stageLabel(stage, keyOnly)!)
const refusalKeys = Object.keys(refusals).map(text => refusalText(keyOnly, text, {}, ''))
const badgeKeys = Object.entries(badges).map(([text, label]) => badgeText(keyOnly, text, label))
const causeKeys = Object.entries(causes).flatMap(([text, pair]) =>
  Object.values(causeText(keyOnly, { text, ...pair })))

it('matches every filament refusal and its parameters to the server', () => {
  for (const [text, { template, params }] of Object.entries(refusals)) {
    const key = `archive.refusal.${text}`
    expect(en[key], key).toBe(template)
    for (const catalog of Object.values(catalogs)) {
      expect(catalog[key], key).toBeTruthy()
      expect(placeholders(catalog[key]), key).toEqual(params.map(name => `{${name}}`))
    }
  }
})

it('formats numeric refusal parameters in the selected locale and preserves strings', () => {
  const t = translator('de')
  expect(refusalText(t, 'manual_floor', { grams: 12.5 }, 'Server sentence')).toBe(
    'Für diesen Druck wurden 12,5 g manuell auf der Spule erfasst. Diese Menge kann hier nicht verringert werden.')
  expect(refusalText(t, 'deduction_evidence', { grams: '12.50', used_at: '10:30' }, '')).toContain('(12.50 g, 10:30)')
})

it('shows the server sentence if a refusal parameter is missing', () => {
  expect(refusalText(translator('de'), 'deduction_evidence', { grams: 12.5 }, 'Server sentence')).toBe('Server sentence')
})

it('keeps button names in filament instructions consistent with each screen', () => {
  const quotes = { en: "''", de: '„“', es: '«»', it: '«»', ja: '「」' }
  for (const [locale, catalog] of Object.entries(catalogs)) {
    const [open, close] = quotes[locale]
    function check(text: string, ...labels: string[]) {
      for (const label of labels) {
        expect(catalog[`archive.refusal.${text}`], `${locale} ${text}`).toContain(open + catalog[label] + close)
      }
    }
    check('lower_only', 'spools.use')
    check('already_deducted', 'archive.keep_the_existing_deduction')
    check('deduction_evidence', 'archive.keep_the_existing_deduction')
    for (const text of ['unknown_print_time', 'unknown_balance_time', 'spool_added', 'balance_set_after_print']) {
      check(text, 'archive.no_further_deduction')
    }
    if (locale === 'en') {
      // These released English sentences have no quotation marks.
      expect(en['archive.refusal.reconciliation_required']).toBe(
        `The spool had less filament than this print used. Open the print and choose ${en['archive.another_roll_took_over']} or ${en['archive.keep_as_recorded']}.`)
      expect(en['archive.refusal.remove_entries']).toBe(
        `Remove the spool entries to choose ${en['archive.no_further_deduction'].toLowerCase()}, or choose ${en['archive.deduct_filament']}.`)
    } else {
      check('reconciliation_required', 'archive.another_roll_took_over', 'archive.keep_as_recorded')
      check('remove_entries', 'archive.no_further_deduction', 'archive.deduct_filament')
    }
  }
})

it('matches each archive badge to the server verbatim', () => {
  for (const [text, label] of Object.entries(badges)) {
    expect(en[`archive.badge.${text}`], text).toBe(label)
  }
})

it('matches every accounting explanation and next step to the server verbatim', () => {
  for (const [text, pair] of Object.entries(causes)) {
    expect(en[`archive.cause.${text}.title`], text).toBe(pair.title)
    expect(en[`archive.cause.${text}.next`], text).toBe(pair.next_step)
  }
})

it('translates Vigil detection time and the slow printer warning in every catalogue', () => {
  for (const catalog of Object.values(catalogs)) {
    expect(catalog['vis.detection_time']).toContain('{ms}')
    expect(catalog['vis.slow_detection']).toBeTruthy()
    if (catalog !== en) {
      expect(catalog['vis.detection_time']).not.toBe(en['vis.detection_time'])
      expect(catalog['vis.slow_detection']).not.toBe(en['vis.slow_detection'])
    }
  }
})

it('uses the same Raise3D menu name in the label, setup hint and connection error', () => {
  expect(de['setupPrinter.raise3d_label']).toBe('Raise3D (Remote Access API)')
  for (const catalog of Object.values(catalogs)) {
    const menu = catalog['setupPrinter.raise3d_label'].slice('Raise3D ('.length, -1)
    expect(catalog['setupPrinter.raise3d_hint']).toContain(menu)
    expect(catalog['setupPrinter.raise3d_wrong_type']).toContain(menu)
  }
})

it('keeps the sorted printer stages distinct and translated in every catalogue', () => {
  expect(stages).toEqual([...new Set(stages)].sort())
  expect(new Set([...stageKeys, 'stage.numbered']).size).toBe(stages.length + 1)
  stages.forEach((stage, index) => {
    const key = stageKeys[index]
    expect(key).toBe('stage.' + stage.toLowerCase().match(/[a-z0-9]+/g)!.join('_'))
    expect(en[key]).toBe(stage)
    for (const catalog of Object.values(catalogs)) expect(catalog[key], key).toBeTruthy()
  })
  expect(en['stage.numbered']).toBe('Stage {n}')
  for (const catalog of Object.values(catalogs)) expect(catalog['stage.numbered']).toContain('{n}')
})

it('translates only known printer stages and whole stage numbers', () => {
  const t = translator('de')
  expect(stageLabel('Auto bed leveling', translator('en'))).toBe('Auto bed leveling')
  expect(stageLabel('Auto bed leveling', t)).toBe('Automatische Bettnivellierung')
  expect(stageLabel('Stage 91', t)).toBe('Phase 91')
  for (const stage of ['Paused: Filament ran out', 'New stage', 'Paused M400', 'Stage 1.5', 'Stage 91 extra', null, '']) {
    expect(stageLabel(stage, t)).toBe(stage)
  }
})

for (const [locale, messages] of Object.entries(catalogs)) {
  it(`${locale} has every message, placeholder and required plural form`, () => {
    expect(Object.keys(messages).sort()).toEqual([...keys].sort())
    const categories = new Intl.PluralRules(locale).resolvedOptions().pluralCategories
    for (const [key, value] of Object.entries(messages)) {
      expect(value.trim(), key).not.toBe('')
      for (const term of en[key].match(/\b(ODIN|AMS|Bambu|Klipper|HMS|PLA|Pro|Education|Enterprise)\b/g) ?? []) {
        expect(value, key).toContain(term)
      }
      expect(placeholders(value), key).toEqual(placeholders(en[key]))
      if (plural.test(key)) {
        const base = key.replace(plural, '')
        for (const category of categories) expect(messages).toHaveProperty([base + '_' + category])
        expect(placeholders(value), key).toEqual(placeholders(messages[base + '_other']))
      }
    }
  })
}

it('localizes missing names without replacing user names that match the English defaults', () => {
  const t = translator('de')
  expect(displayName({}, t('common.unnamed_print'))).toBe('Unbenannter Druck')
  expect(displayName({ item_name: 'Unnamed print' }, t('common.unnamed_print'))).toBe('Unnamed print')
  for (const name of [getShortName, slotFullName]) {
    expect(name(null, t('slot.empty'))).toBe(de['slot.empty'])
    expect(name('Empty', t('slot.empty'))).toBe('Empty')
  }
})

it('interpolates values once and keeps the old fallback form', () => {
  const t = translator('en')
  expect(t('missing', 'Fallback')).toBe('Fallback')
  expect(t('missing')).toBe('missing')
  expect(t('jobs.automatic', { name: '$& {printer}', printer: '<b>X</b>' }))
    .toBe('"$& {printer}" will be uploaded to <b>X</b> and the print will start automatically.')
  expect(t('nav.queue', { count: 1 })).toBe('1 job waiting')
  expect(t('nav.queue', { count: 0 })).toBe('0 jobs waiting')
  expect(translator('ja')('nav.queue', { count: 1 })).toBe('待機列のジョブ 1 件')
})

it('selects each fleet count independently and pluralizes schedule units', () => {
  const de = translator('de')
  const es = translator('es')
  expect(de('floor.counts', { count: 1, printing: 1, ready: de('floor.ready', { count: 2 }) }))
    .toBe('1 druckt · 2 im Leerlauf')
  expect(es('floor.counts', { count: 2, printing: 2, ready: es('floor.ready', { count: 1 }) }))
    .toBe('2 imprimiendo · 1 lista')
  expect(es('lane.jobs', { count: 1 })).toBe('1 trabajo')
  expect(es('lane.jobs', { count: 2 })).toBe('2 trabajos')
  expect(translator('it')('lane.days', { count: 1 })).toBe('1 giorno')
  expect(de('lane.hours', { count: 1 })).toBe('1 Stunde')
})

it('translates the scheduler offline limit in skipped job alerts', () => {
  const alert: Alert = {
    id: 1, user_id: 1, job_id: 2, printer_id: null, spool_id: null, job_name: 'Part',
    printer_name: null, spool_name: null, is_read: false, is_dismissed: false, created_at: '2026-10-12T12:00:00Z',
    alert_type: 'queue_skipped', severity: 'warning', title: 'Job could not be scheduled', message: 'Server message',
    metadata_json: { reason: 'printer_offline_long', hours: 72 },
  }
  for (const locale of ['de', 'es', 'it', 'ja'] as const) {
    const message = alertMessage(alert, translator(locale))
    expect(message).toContain('72')
    expect(message).not.toBe(alertMessage(alert, translator('en')))
  }
  alert.metadata_json = { reason: 'printer_offline_long', hours: 1 }
  expect(alertMessage(alert, translator('en'))).toBe(
    'Planning skips printers that have been offline for more than 1 hour, and no other printer can take this job.')
})

it('pluralizes the number of jobs ahead on a busy printer', () => {
  const line = (ahead: number) => waitingLine({ code: 'printer_busy', ahead }, translator('es'))
  expect(line(1)).toBe('Detrás de 1 trabajo en esta impresora')
  expect(line(2)).toBe('Detrás de 2 trabajos en esta impresora')
  expect(line(1000000)).toBe('Detrás de 1000000 trabajos en esta impresora')
})

it('keeps the server’s case for waiting details outside English', () => {
  const reason = { code: 'dispatch_refused', detail: 'eSun PLA required' }
  expect(waitingLine(reason)).toBe('ESun PLA required')
  expect(waitingLine(reason, translator('de'), 'de')).toBe(reason.detail)
  expect(waitingLine(reason, translator('ja'))).toBe(reason.detail)
})

it('keeps future waiting codes verbatim and labels reservations without losing server details', () => {
  const t = translator('de')
  for (const code of ['__proto__', 'NEW_phase-2']) expect(waitingLine({ code }, t)).toBe(code)
  expect(waitingLine({ code: 'printer_reserved' }, t)).toBe('Drucker reserviert')
  expect(waitingLine({ code: 'printer_reserved', detail: 'Until 18:20' }, t)).toBe('Until 18:20')
})

it('preserves English sentences and selects units, seconds and plate counts independently', () => {
  const t = translator('en')
  expect(t('nextPrint.wait', { minutes: t('nextPrint.interval', { count: 2 }), count: 1 })).toBe('Counts are read at most every 2 minutes; the next read is possible in about 1 second.')
  expect(t('nextPrint.reads', { count: 1 })).toBe('Counts are read at most every 1 minute.')
  expect(t('nextPrint.queue_all_suggested', { plates: '3 plates' })).toBe('Queue all suggested (3 plates)')
  expect(t('nextPrint.queue_next_products', { MAX_PRODUCTS: 100, plates: '100 plates' })).toBe('Queue next 100 products (100 plates)')
  expect(t('outside.bound_qualified', { print_job_id: 5 })).toBe('Outside print 5 bound and recipe qualified. Inspect the pieces before stock acceptance.')
  expect(t('price.total_for_units', { count: 1 })).toBe('Total for 1 units')
  const es = translator('es')
  expect(es('price.total_for_units', { count: 1 })).toBe('Total por 1 unidad')
  expect(es('price.bed_price_units_per_bed', { count: 1 })).toContain('1 unidad por placa')
  expect(es('nextPrint.wait', { minutes: es('nextPrint.interval', { count: 2 }), count: 1 })).toContain('1 segundo.')
  for (const count of [1, 2]) {
    expect(es('nextPrint.ready', { count, plates: es('nextPrint.plates', { count }), product: 'Mini' }))
      .toContain(count === 1 ? '1 placa, lista' : '2 placas, listas')
    expect(translator('it')('purchase.change', { count, value: 'Mini', detail: '12', reference: 'B' }))
      .toContain(count === 1 ? '1 pezzo' : '2 pezzi')
  }
})

it('keeps the original timeline units in English and localizes hours and minutes', () => {
  expect(durationLabel(90, translator('ja'))).toBe('1時間30分')
  expect(durationLabel(30, translator('de'))).toBe('30 Min.')
  expect(durationLabel(120, translator('en'))).toBe('2h 0m')
  expect(durationLabel(0, translator('en'))).toBe('0m')
})

const statusCodes = [
  [shippingStateLabel, ['not_prepared', 'manually_reviewed', 'needs_review']],
  [conflictStateLabel, ['conflict', 'unknown', 'within_entered_total']],
  [purchaseRowLabel, ['ready', 'already_recorded', 'needs_review']],
  [finishStockLabel, ['prepared', 'no_sellable_output']],
  [bulkActionLabel, ['cancel', 'set_priority', 'delete', 'hold', 'unhold', 'reschedule']],
  [recipeStateLabel, ['Recipe ambiguous', 'No qualified recipe']],
  [maintenanceStateLabel, ['warn', 'hold']],
  [healthLabel, ['history incomplete', 'attention required', 'none']],
  [timelineEventLabel, ['dispatch_uploading', 'dispatch_starting', 'dispatch_dispatched', 'dispatch_failed', 'gate_refused', 'started', 'paused', 'resumed', 'runout', 'hms', 'completed', 'failed', 'cancelled', 'inspection_recorded', 'summary_sent', 'bed_clear_confirmed']],
] as const

for (const locale of ['de', 'es', 'it', 'ja'] as const) {
  it(`labels stored values in ${locale} without guessing unknown values`, () => {
    const t = translator(locale)
    const en = translator('en')
    for (const [label, values] of statusCodes) {
      for (const value of values) {
        const original = label === bulkActionLabel ? value : value.replace(/_/g, ' ')
        expect(label(value, en)).toBe(original)
        expect(label(value, t), value).not.toBe(original)
      }
      for (const unknown of ['NEW_phase-2', '__proto__', 'constructor']) expect(label(unknown, t)).toBe(unknown)
    }
    expect(t('piece.mandatory')).toContain(t('piece.required'))
    expect(t('piece.elective')).toContain(t('piece.optional'))
  })
}

function walk(node: ts.Node, visit: (child: ts.Node) => void) {
  visit(node)
  ts.forEachChild(node, child => walk(child, visit))
}

const productionFiles = ts.sys.readDirectory('src', ['.ts', '.tsx'], ['**/*.test.*', '**/test/**'])

it('scans production files in each translated directory', () => {
  for (const domain of ['jobs', 'orders', 'models', 'archives', 'printers', 'education', 'vision']) {
    for (const folder of ['pages', 'components']) {
      const path = `src/${folder}/${domain}/`
      expect(productionFiles.some(file => file.startsWith(path)), path).toBe(true)
    }
  }
  expect(productionFiles).toContain('src/hooks/usePushNotifications.ts')
  expect(productionFiles).toContain('src/main.tsx')
})

it('keeps translated labels out of stored values, identifiers and comparisons', () => {
  const violations: string[] = []
  const identifiers = new Set(['option', 'key', 'value', 'name', 'id', 'htmlFor'])
  const isTranslator = (expr: ts.Expression) => ts.isIdentifier(expr) && expr.text === 't'
  for (const file of productionFiles) {
    const text = ts.sys.readFile(file)!
    if (!/\bt\b/.test(text)) continue
    const source = ts.createSourceFile(file, text, ts.ScriptTarget.Latest, true)
    function check(node: ts.Node) {
      walk(node, child => {
        if (!ts.isCallExpression(child)) return
        if (isTranslator(child.expression) || child.arguments.some(isTranslator)) {
          violations.push(`${file}:${source.getLineAndCharacterOfPosition(child.getStart()).line + 1} ${node.getText()}`)
        }
      })
    }
    walk(source, node => {
      if (ts.isBinaryExpression(node) && /^(===?|!==?|[<>]=?)$/.test(node.operatorToken.getText())) check(node)
      if (ts.isCaseClause(node) || ts.isSwitchStatement(node)) check(node.expression)
      // Without an explicit value, the browser submits the option's label.
      if (ts.isJsxElement(node) && node.openingElement.tagName.getText() === 'option' &&
        !node.openingElement.attributes.properties.some(p => ts.isJsxAttribute(p) && p.name.getText() === 'value')) {
        node.children.forEach(check)
      }
      if (!ts.isJsxAttribute(node) || !node.initializer) return
      const name = node.name.getText()
      if (!identifiers.has(name) && !name.startsWith('data-')) return
      const tag = node.parent.parent.tagName.getText()
      // These props are visible text in summaries and chart legends.
      if (name === 'value' && ['StatCard', 'Row', 'Line'].includes(tag)) return
      if (name === 'name' && tag === 'Line') return
      check(node)
    })
  }
  expect(violations).toEqual([])
})

it('resolves all literal translation calls and uses every new key', () => {
  const used = new Set([...stageKeys, ...causeKeys, ...badgeKeys, ...refusalKeys])
  for (const file of productionFiles) {
    const source = ts.sys.readFile(file)!
    if (!/\bt\s*\(/.test(source)) continue
    walk(ts.createSourceFile(file, source, ts.ScriptTarget.Latest, true), node => {
      if (!ts.isCallExpression(node) || !ts.isIdentifier(node.expression) || node.expression.text !== 't') return
      const key = node.arguments[0]
      if (!key || !ts.isStringLiteralLike(key)) return
      used.add(key.text)
      // These tokens are replaced by React elements at render time.
      if (['general.apply_reporting', 'general.upgrade_finish', 'general.upgrade_real_times', 'general.upgrade_planning', 'notify.register_app',
        'rack.last', 'plate.at', 'jobs.unresolved', 'jobs.checked', 'upload.pieces', 'library.link_to_see_cost_and_price', 'library.actual_cost_over_count_prints'].includes(key.text)) return
      const parent = node.parent
      const values = ts.isCallExpression(parent) && parent.expression.getText() === 'renderNamed' && parent.arguments[0] === node
        ? parent.arguments[1] : node.arguments[1]
      const supplied: string[] = []
      if (values) {
        if (!ts.isObjectLiteralExpression(values) || values.properties.some(ts.isSpreadAssignment)) return
        for (const property of values.properties) {
          if (property.name && ts.isIdentifier(property.name)) supplied.push(property.name.text)
        }
      }
      const message = en[key.text] ?? en[key.text + '_other']
      if (message) for (const token of placeholders(message)) {
        // These older screens split the text to insert formatted values.
        if (key.text === 'spoolTag.missing' && token === '{uid}') continue
        if ((key.text === 'spoolImport.ready' || key.text === 'spoolImport.ready_create') && token === '{number}') continue
        if ((key.text === 'window.current' || key.text === 'window.next') && token === '{printers}') continue
        if (key.text === 'settings.requires_license' && token === '{tier}') continue
        expect(supplied, file + ' ' + key.text).toContain(token.slice(1, -1))
      }
    })
  }
  const defined = new Set(keys.map(key => key.replace(plural, '')))
  expect([...used].filter(key => !defined.has(key))).toEqual([])
  // The original catalog ended here and includes unused keys for future screens.
  const added = keys.slice(keys.indexOf('time.remaining') + 1)
  expect(added.filter(key => !used.has(key.replace(plural, '')))).toEqual([])
})

// Theme and hardware names, units, version and count prefixes, priority and close glyph.
const exceptions = new Set([
  // Product names, ODIN's expanded name, and example username and license format.
  'Vigil', 'Vigil AI', '&middot;', 'Esc', 'F', 'J', 'S',
  'PRO', 'Bambu Lab', 'Prusa', 'Klipper', 'Orchestrated Dispatch & Inventory Network', 'admin', 'ODIN-XXXX-XXXX-XXXX-XXXX',
  // The stored English branding defaults.
  'Scheduler', 'System Online',
  // Literal activation examples and addresses, CSV headers, font specimens and code samples.
  'you@example.com', 'ODIN-XXXX-XXXX-XXXX', 'runsodin.com/portal/trial', 'O.D.I.N.', 'https://support.example.com',
  'username,email,password,role', 'Aa Bb Cc 0123456789', 'const printer = await connect("192.168.1.100")', 'printer.status = "idle"',
  'Lorem ipsum dolor sit amet, consectetur adipiscing elit. Sed do eiusmod tempor incididunt ut labore et dolore magna aliqua. Ut enim ad minim veniam.',
  // Units, file patterns, webhook addresses and credential formats, example field key.
  '/kWh', 'GiB', 'MiB', '*.old.3mf', 'https://discord.com/api/webhooks/...', 'https://hooks.slack.com/services/...', 'https://ntfy.sh/your-topic',
  'bot_token|chat_id', 'user_key|api_token', 'phone_number_id|recipient_phone|access_token', '@BotFather', '@userinfobot',
  '· HTTP', 'purchase_order', 'admin@example.com',
  // Identity provider names, protocols, URL examples and callback paths.
  'school.example.org', 'https://provider.example/.well-known/openid-configuration', 'https://...', 'Google Classroom', 'Canvas LTI 1.3',
  '/callback', '/login', '/launch', '/jwks', 'IP', 'Syslog TCP (RFC 5424)', 'https://siem.example/events', 'syslog://siem.example:6514',
  'SMTP.SendAsApp', 'Microsoft 365', 'http://192.168.1.100:7912', 'smtp.gmail.com', 'your@email.com', 'odin@yourdomain.com', 'https://odin.example.com',
  'Classic', 'Foundry', 'Fjord', 'Education', 'AMS', 'HMS', 'P', '°C', '&times;',
  'Bambu', 'AI', 'X mm', 'Y mm', 'Home Assistant', 'Tasmota (HTTP)', 'Moonraker / PrusaLink', 'Moonraker', 'PrusaLink', 'Elegoo', 'Anycubic LAN', 'OctoPrint', 'Ultimaker', 'Raise3D', 'g', 'mm', 'C', 'ID', 'AMS (0–3)', 'v', 'x',
  // Product names, materials, code examples, units, paper sizes and file formats.
  'Amazon, MatterHackers...', 'Bambu Lab, Polymaker, eSUN...', 'Nylon (', '(Polycarbonate)', 'FF5733', 'SPL-XXXXXXXX',
  'h @', 'm', '/g', 'g /', 'Spoolman #', '· Spoolman #', 'US Letter', 'A4', '(mm)', 'PDF', 'PNG', 'h', 'SHA-256:', 'ETSY-12345', 'YODA-001', 'SKU', 'SKU:', 'USPS', 'UPS', 'FedEx', 'DHL', 'store.myshopify.com', 'Square:'])
const attributes = new Set(['aria-label', 'aria-valuetext', 'title', 'placeholder', 'alt', 'label', 'description', 'action', 'subtitle', 'message', 'confirmText', 'submitLabel', 'cancelText', 'closeLabel', 'clearLabel', 'helpLabel', 'text', 'dueLabel'])

it('keeps visible English out of production screens', () => {
  const violations: string[] = []
  for (const file of productionFiles) {
    const source = ts.createSourceFile(file, ts.sys.readFile(file)!, ts.ScriptTarget.Latest, true)
    function check(node: ts.Node, text: string) {
      if (/[a-z]/i.test(text) && !exceptions.has(text.trim())) {
        violations.push(`${file}:${source.getLineAndCharacterOfPosition(node.getStart()).line + 1} ${text.trim()}`)
      }
    }
    function expression(node: ts.Expression) {
      if (ts.isStringLiteralLike(node)) check(node, node.text)
      else if (ts.isTemplateExpression(node)) {
        check(node.head, node.head.text)
        for (const span of node.templateSpans) check(span.literal, span.literal.text)
      } else if (ts.isConditionalExpression(node)) {
        expression(node.whenTrue)
        expression(node.whenFalse)
      } else if (ts.isBinaryExpression(node)) expression(node.right)
    }
    walk(source, node => {
      if (ts.isCallExpression(node) && /^(alert|setTierError|confirm|toast(?:\.(?:error|success))?|setError|setTestMessage|setSubmitError|setCameraMessage|setFailure|setAlertPrefsError|setSmtpError|window\.confirm|setRangeError|setNotice|setMessage|setForgotError|setCatalogueError|setPurchaseError|setFormError|setProblem|report)$/.test(node.expression.getText())) {
        if (node.arguments[0]) expression(node.arguments[0])
      }
      if (ts.isJsxText(node)) check(node, node.text)
      if (ts.isJsxExpression(node) && node.expression && !ts.isJsxAttribute(node.parent)) expression(node.expression)
      if (!ts.isJsxAttribute(node) || !node.initializer) return
      const licenseText = node.name.getText() === 'what' && node.parent.parent.tagName.getText() === 'RequiresLicense'
      if (!licenseText && !attributes.has(node.name.getText())) return
      if (ts.isStringLiteral(node.initializer)) check(node, node.initializer.text)
      if (ts.isJsxExpression(node.initializer) && node.initializer.expression) expression(node.initializer.expression)
    })
  }
  expect(violations).toEqual([])
})
