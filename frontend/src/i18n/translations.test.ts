import '../test/preloadLocales'
import ts from 'typescript'
import { expect, it } from 'vitest'
import { translator } from './translate'
import { shippingStateLabel, conflictStateLabel, purchaseRowLabel, finishStockLabel } from '../components/orders/orderValues'
import { bulkActionLabel, recipeStateLabel, maintenanceStateLabel, healthLabel, timelineEventLabel } from '../components/jobs/jobUtils'
import { waitingLine } from '../components/jobs/waitingLine'
import { displayName } from '../utils/displayName'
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

const screenDirectories = ['jobs', 'orders', 'models', 'archives', 'printers'].flatMap(domain => ['pages', 'components'].map(folder => {
  const path = 'src/' + folder + '/' + domain
  return { path, files: ts.sys.readDirectory(path, ['.tsx', '.ts'], ['**/*.test.*', '**/Timelapse*.tsx']) }
}))

it('scans production files in each translated directory', () => {
  for (const { path, files } of screenDirectories) expect(files.length, path).toBeGreaterThan(0)
})

const settingsScreens = [
  'pages/admin/Settings.tsx',
  'components/shared/RequiresLicense.tsx',
  'components/admin/GeneralTab.tsx',
  'components/admin/ThemeSettings.tsx',
  'components/admin/RemoteAccessStatus.tsx',
  'components/admin/DisplayCurrencySetting.tsx',
  'components/admin/EnergyTariffSetting.tsx',
  'components/admin/FarmTimeZoneSetting.tsx',
  'components/admin/AttendedHoursSetting.tsx',
  'components/admin/NotificationsTab.tsx',
  'components/admin/TemperatureAlertsCard.tsx',
  'components/admin/PauseRemindersCard.tsx',
  'components/admin/AlertQuietHoursZone.tsx',
  'components/admin/OfflineAlertDelay.tsx',
  'api/notifications.ts',
  'pages/admin/Branding.tsx',
  'pages/admin/Admin.tsx',
  'components/admin/LicenseTab.tsx',
  'components/admin/LicenseSelection.tsx',
  'components/admin/LicenseRenewalBanner.tsx',
  'components/admin/SystemTab.tsx',
  'components/admin/BackupRestore.tsx',
  'components/admin/UpdateSettings.tsx',
  'components/admin/TroubleshootingPanel.tsx',
  'components/admin/LogViewer.tsx',
  'components/admin/SystemNoticesBanner.tsx',
  'components/admin/LibraryFolders.tsx',
  'components/admin/WebhookSettings.tsx',
  'components/admin/AutomationHooks.tsx',
  'components/admin/CustomFieldsSettings.tsx',
  'components/admin/ReportScheduleManager.tsx',
  'components/admin/ChargebackReport.tsx',
  'components/admin/BudgetCard.tsx',
  'components/admin/FilamentCatalogueSettings.tsx',
  'components/admin/OpenCatalogueSettings.tsx',
  'components/admin/SliceFactsBackfill.tsx',
  'pages/admin/Permissions.tsx',
  'pages/admin/RestoreSuperadmin.tsx',
  'components/admin/OIDCSettings.tsx',
  'components/admin/OIDCGroupSettings.tsx',
  'components/admin/IPAllowlistSettings.tsx',
  'components/admin/GroupManager.tsx',
  'components/admin/OrgManager.tsx',
  'components/admin/QuotaManager.tsx',
  'components/admin/RosterSettings.tsx',
  'pages/admin/AuditLogs.tsx',
  'components/admin/AuditIntegritySettings.tsx',
  'components/admin/DataRetentionSettings.tsx',
  'api/controlledDownload.ts',
  'utils/auditSentence.ts',
]

const frameScreens = [
  'App.tsx',
  'api/system.ts',
  'components/shared/GlobalSearch.tsx',
  'components/shared/ErrorBoundary.tsx',
  'components/shared/GettingStartedChecklist.tsx',
  'components/shared/KeyboardShortcutsModal.tsx',
  'components/shared/ProBadge.tsx',
  'components/shared/ProGate.tsx',
  'components/shared/UpgradeBanner.tsx',
  'components/ui/HelpTooltip.tsx',
  'components/ui/MobileBottomNav.tsx',
  'components/notifications/AlertBell.tsx',
  ...['pages/auth', 'components/auth'].flatMap(path =>
    ts.sys.readDirectory('src/' + path, ['.tsx', '.ts'], ['**/*.test.*']).map(file => file.slice(4))),
]

const inventoryAndDashboard = [
  'pages/inventory/Consumables.tsx',
  'components/reporting/EnergyWidget.tsx',
  'pages/dashboard/TVDashboard.tsx',
  'pages/dashboard/Overlay.tsx',
  'pages/dashboard/SectionErrorBoundary.tsx',
]

const analyticsScreens = [
  'pages/analytics/Analytics.tsx',
  'pages/analytics/CostPerPrint.tsx',
  'pages/analytics/PrintLog.tsx',
  'pages/analytics/Utilization.tsx',
  'pages/analytics/metricFormat.ts',
]

const screens = [
  ...analyticsScreens,
  ...inventoryAndDashboard,
  ...frameScreens,
  ...settingsScreens,
  'components/layout/Sidebar.tsx',
  'components/layout/MobileHeader.tsx',
  'components/layout/NotFound.tsx',
  'components/layout/ThemePicker.tsx',
  'components/layout/ThemeToggle.tsx',
  'components/foundry/NeedsYouBanner.tsx',
  'components/foundry/PrinterCard.tsx',
  'components/foundry/PrinterRows.tsx',
  'components/foundry/PrinterSurfaces.tsx',
  'components/foundry/Floor.tsx',
  'components/foundry/SlotTile.tsx',
  'components/foundry/DensityToggle.tsx',
  'components/foundry/ScheduleLane.tsx',
  'components/foundry/DoneBeforeWindowCard.tsx',
  'components/foundry/UnaccountedFilament.tsx',
  'pages/dashboard/Dashboard.tsx',
  'components/foundry/CameraView.tsx',
  'components/inventory/PrinterGramReading.tsx',
  'components/shared/ControlledAudience.tsx',
  'components/shared/ControlledPart.tsx',
  'components/shared/ControlledRetention.tsx',
  'components/ui/PageHeader.tsx',
  'components/ui/SpoolRing.tsx',
  'components/ui/StatusBadge.tsx',
  'pages/notifications/AlertGroupRow.tsx',
  'pages/notifications/AlertTitle.tsx',
  'pages/notifications/Alerts.tsx',
  'pages/inventory/Spools.tsx',
  'components/inventory/SpoolCard.tsx',
  'components/inventory/SpoolGrid.tsx',
  'components/inventory/SpoolFilters.tsx',
  'components/inventory/SpoolHistory.tsx',
  'components/inventory/spoolLength.ts',
  'components/inventory/SpoolModals.tsx',
  'components/inventory/SpoolEditModals.tsx',
  'components/inventory/CustomFieldsInputs.tsx',
  'components/inventory/PurchaseEvidenceModal.tsx',
  'components/inventory/BulkReceive.tsx',
  'components/inventory/receivingCsv.ts',
  'components/inventory/SpoolTagsSection.tsx',
  'components/inventory/CataloguePicker.tsx',
  'components/inventory/FindByTagModal.tsx',
  'components/inventory/CreateFromTag.tsx',
  'components/inventory/LastScanPicker.tsx',
  'components/inventory/QRScannerModal.tsx',
  'components/inventory/RfidMatchNotice.tsx',
  'components/inventory/RfidOnboarding.tsx',
  'components/inventory/webNfc.ts',
  'components/inventory/FilamentLibraryView.tsx',
  'components/inventory/OpenCatalogueSearch.tsx',
  'components/inventory/FilamentDemand.tsx',
  'components/inventory/StockReliability.tsx',
  'components/inventory/InventoryConflicts.tsx',
  'components/inventory/InventoryExport.tsx',
  'components/inventory/SpoolmanImportModal.tsx',
  'components/inventory/SpoolmanDeliveries.tsx',
  'components/inventory/SpoolmanLinkConflicts.tsx',
  'pages/inventory/LabelDesigner.tsx',
  'components/inventory/LabelCanvas.tsx',
  'components/inventory/PrintLabelSheets.tsx',
  'components/ui/CodeScanner.tsx',
  'utils/bulkUpdate.ts',
  ...screenDirectories.flatMap(({ files }) => files.map(file => file.slice(4))),
  'components/shared/UpgradeModal.tsx',
  'components/ui/SearchInput.tsx',
  'components/shared/AmsMappingEditor.tsx',
  'components/shared/DetailDrawer.tsx',
  'components/shared/ConfirmModal.tsx',
  'components/ui/ExpandableNote.tsx',
  'components/ui/Modal.tsx',
  'hooks/useJobMutations.ts',
  'utils/farmTime.ts',
  'utils/scanCodes.ts',
  'utils/orderLabels.ts',
]

function walk(node: ts.Node, visit: (child: ts.Node) => void) {
  visit(node)
  ts.forEachChild(node, child => walk(child, visit))
}

const productionFiles = ts.sys.readDirectory('src', ['.ts', '.tsx'], ['**/*.test.*', '**/test/**'])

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
  const used = new Set<string>()
  for (const file of productionFiles) {
    const source = ts.sys.readFile(file)!
    if (!/\bt\s*\(/.test(source)) continue
    walk(ts.createSourceFile(file, source, ts.ScriptTarget.Latest, true), node => {
      if (!ts.isCallExpression(node) || !ts.isIdentifier(node.expression) || node.expression.text !== 't') return
      const key = node.arguments[0]
      if (!key || !ts.isStringLiteralLike(key)) return
      used.add(key.text)
      if (!settingsScreens.includes(file.slice(4)) && !frameScreens.includes(file.slice(4)) && !inventoryAndDashboard.includes(file.slice(4)) &&
        !analyticsScreens.includes(file.slice(4)) &&
        !/^src\/(pages|components)\/(jobs|orders|models|archives|printers)\//.test(file)) return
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
  'PRO', 'Bambu Lab', 'Prusa', 'Klipper', 'Orchestrated Dispatch & Inventory Network', 'admin', 'ODIN-XXXX-XXXX-XXXX-XXXX',
  // The stored English branding defaults.
  'Scheduler', 'System Online',
  // Literal activation examples and addresses, CSV headers, font specimens and code samples.
  'you@example.com', 'ODIN-XXXX-XXXX-XXXX', 'runsodin.com/portal/trial', 'O.D.I.N.', 'https://support.example.com',
  'username,email,password,role', 'Aa Bb Cc 0123456789', 'const printer = await connect("192.168.1.100")', 'printer.status = "idle"',
  'Lorem ipsum dolor sit amet, consectetur adipiscing elit. Sed do eiusmod tempor incididunt ut labore et dolore magna aliqua. Ut enim ad minim veniam.',
  // Units, file patterns, webhook addresses and credential formats, example field key.
  '/kWh', 'GiB', '*.old.3mf', 'https://discord.com/api/webhooks/...', 'https://hooks.slack.com/services/...', 'https://ntfy.sh/your-topic',
  'bot_token|chat_id', 'user_key|api_token', 'phone_number_id|recipient_phone|access_token', '@BotFather', '@userinfobot',
  '· HTTP', 'purchase_order', 'admin@example.com',
  // Identity provider names, protocols, URL examples and callback paths.
  'school.example.org', 'https://provider.example/.well-known/openid-configuration', 'https://...', 'Google Classroom', 'Canvas LTI 1.3',
  '/callback', '/login', '/launch', '/jwks', 'IP', 'Syslog TCP (RFC 5424)', 'https://siem.example/events', 'syslog://siem.example:6514',
  'SMTP.SendAsApp', 'Microsoft 365', 'http://192.168.1.100:7912', 'smtp.gmail.com', 'your@email.com', 'odin@yourdomain.com', 'https://odin.example.com',
  'Classic', 'Foundry', 'Fjord', 'Education', 'AMS', 'HMS', 'P', '°C', '&times;',
  'Bambu', 'AI', 'X mm', 'Y mm', 'Home Assistant', 'Tasmota (HTTP)', 'Moonraker / PrusaLink', 'Moonraker', 'PrusaLink', 'Elegoo', 'Anycubic LAN', 'OctoPrint', 'Ultimaker', 'g', 'mm', 'C', 'ID', 'AMS (0–3)', 'v', 'x',
  // Product names, materials, code examples, units, paper sizes and file formats.
  'Amazon, MatterHackers...', 'Bambu Lab, Polymaker, eSUN...', 'Nylon (', '(Polycarbonate)', 'FF5733', 'SPL-XXXXXXXX',
  'h @', 'm', '/g', 'g /', 'Spoolman #', '· Spoolman #', 'US Letter', 'A4', '(mm)', 'PDF', 'PNG', 'h', 'SHA-256:', 'ETSY-12345', 'YODA-001', 'SKU', 'SKU:', 'USPS', 'UPS', 'FedEx', 'DHL', 'store.myshopify.com', 'Square:'])
const attributes = new Set(['aria-label', 'aria-valuetext', 'title', 'placeholder', 'alt', 'label', 'description', 'subtitle', 'message', 'confirmText', 'submitLabel', 'cancelText', 'closeLabel', 'clearLabel', 'helpLabel', 'text', 'dueLabel'])

it('keeps visible English out of the daily screens', () => {
  const violations: string[] = []
  for (const file of screens) {
    const source = ts.createSourceFile(file, ts.sys.readFile('src/' + file)!, ts.ScriptTarget.Latest, true)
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
