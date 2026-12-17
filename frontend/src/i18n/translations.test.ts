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
  expect(t('nextPrint.wait', { minutes: 2, count: 1 })).toBe('Counts are read at most every 2 minutes; the next read is possible in about 1 seconds.')
  expect(t('nextPrint.reads', { count: 1 })).toBe('Counts are read at most every 1 minutes.')
  expect(t('nextPrint.queue_all_suggested', { plates: '3 plates' })).toBe('Queue all suggested (3 plates)')
  expect(t('nextPrint.queue_next_products', { MAX_PRODUCTS: 100, plates: '100 plates' })).toBe('Queue next 100 products (100 plates)')
  expect(t('outside.bound_qualified', { print_job_id: 5 })).toBe('Outside print 5 bound and recipe qualified. Inspect the pieces before stock acceptance.')
  expect(t('price.total_for_units', { count: 1 })).toBe('Total for 1 units')
  const es = translator('es')
  expect(es('price.total_for_units', { count: 1 })).toBe('Total por 1 unidad')
  expect(es('price.bed_price_units_per_bed', { count: 1 })).toContain('1 unidad por placa')
  expect(es('nextPrint.wait', { minutes: 2, count: 1 })).toContain('1 segundo.')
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

const jobOrderFiles = ['jobs', 'orders'].flatMap(domain => ['pages', 'components'].map(folder => {
  const path = 'src/' + folder + '/' + domain
  return { path, files: ts.sys.readDirectory(path, ['.tsx', '.ts'], ['**/*.test.*']) }
}))

it('scans production files in every Jobs and Orders directory', () => {
  for (const { path, files } of jobOrderFiles) expect(files.length, path).toBeGreaterThan(0)
})

const screens = [
  'components/layout/Sidebar.tsx',
  'components/layout/MobileHeader.tsx',
  'components/layout/NotFound.tsx',
  'components/layout/ThemePicker.tsx',
  'components/layout/ThemeToggle.tsx',
  'pages/printers/Printers.tsx',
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
  'components/printers/PrinterCard.tsx',
  'components/printers/PrintProgress.tsx',
  'components/printers/LivePrintValues.tsx',
  'components/printers/PlateCleared.tsx',
  'components/printers/PauseCause.tsx',
  'components/printers/FaultActions.tsx',
  'components/printers/PrintControls.tsx',
  'components/printers/EmergencyStop.tsx',
  'components/printers/StartNextPanel.tsx',
  'components/printers/AmsDrying.tsx',
  'components/printers/PowerCutDialog.tsx',
  'pages/dashboard/Dashboard.tsx',
  'components/foundry/CameraView.tsx',
  'components/printers/CameraFallback.tsx',
  'components/auth/LoginContinuation.tsx',
  'components/auth/RecoveryCodes.tsx',
  'components/auth/SSOButton.tsx',
  'components/inventory/PrinterGramReading.tsx',
  'components/models/FileFacts.tsx',
  'components/printers/ActiveHms.tsx',
  'components/printers/AmsDryingControls.tsx',
  'components/printers/DispatchRecoveryPanel.tsx',
  'components/printers/FilamentSlotEditor.tsx',
  'components/printers/InstalledNozzles.tsx',
  'components/printers/MaintenanceBanner.tsx',
  'components/printers/PowerBlockerCard.tsx',
  'components/printers/PrintTimeComparison.tsx',
  'components/printers/PrinterDetectionLink.tsx',
  'components/printers/PrinterPanels.tsx',
  'components/printers/ReadTags.tsx',
  'components/printers/RestartQuestion.tsx',
  'components/printers/SkipObjectsDialog.tsx',
  'components/printers/SupportLevel.tsx',
  'components/printers/TrayIdentityConfirm.tsx',
  'components/printers/TraySettings.tsx',
  'components/shared/ControlledAudience.tsx',
  'components/shared/ControlledPart.tsx',
  'components/shared/ControlledRetention.tsx',
  'components/ui/PageHeader.tsx',
  'components/ui/SpoolRing.tsx',
  'components/ui/StatusBadge.tsx',
  'pages/auth/Login.tsx',
  'pages/auth/ResetPassword.tsx',
  'pages/notifications/AlertGroupRow.tsx',
  'pages/notifications/AlertTitle.tsx',
  'pages/notifications/Alerts.tsx',
  'pages/printers/PrinterDetail.tsx',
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
  ...jobOrderFiles.flatMap(({ files }) => files.map(file => file.slice(4))),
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

it('resolves all literal translation calls and uses every new key', () => {
  const used = new Set<string>()
  const files = ts.sys.readDirectory('src', ['.ts', '.tsx'], ['**/*.test.*', '**/test/**'])
  for (const file of files) {
    const source = ts.sys.readFile(file)!
    if (!/\bt\s*\(/.test(source)) continue
    walk(ts.createSourceFile(file, source, ts.ScriptTarget.Latest), node => {
      if (!ts.isCallExpression(node) || !ts.isIdentifier(node.expression) || node.expression.text !== 't') return
      const key = node.arguments[0]
      if (!key || !ts.isStringLiteralLike(key)) return
      used.add(key.text)
      if (!/^src\/(pages|components)\/(jobs|orders)\//.test(file)) return
      // These three tokens are replaced by React elements at render time.
      if (['jobs.unresolved', 'jobs.checked', 'upload.pieces'].includes(key.text)) return
      const values = node.arguments[1]
      const supplied: string[] = []
      if (values) {
        if (!ts.isObjectLiteralExpression(values) || values.properties.some(ts.isSpreadAssignment)) return
        for (const property of values.properties) {
          if (property.name && ts.isIdentifier(property.name)) supplied.push(property.name.text)
        }
      }
      const message = en[key.text] ?? en[key.text + '_other']
      if (message) for (const token of placeholders(message)) {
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
const exceptions = new Set(['Classic', 'Foundry', 'Fjord', 'Education', 'AMS', 'HMS', 'P', '°C', '&times;',
  'Bambu', 'Moonraker', 'PrusaLink', 'Elegoo', 'Anycubic LAN', 'OctoPrint', 'Ultimaker', 'g', 'mm', 'C', 'ID', 'AMS (0–3)', 'v', 'x',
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
    // Only the embedded camera controls appear on Printer Detail. The Cameras route is separate.
    const roots = file === 'components/foundry/CameraView.tsx'
      ? source.statements.filter(node => !ts.isFunctionDeclaration(node) || node.name?.text !== 'FoundryCameras')
      : [source]
    for (const root of roots) walk(root, node => {
      if (ts.isCallExpression(node) && /^(toast(?:\.(?:error|success))?|setError|setNotice|setMessage|setForgotError|setCatalogueError|setPurchaseError|setFormError|setProblem|report)$/.test(node.expression.getText())) {
        if (node.arguments[0]) expression(node.arguments[0])
      }
      if (ts.isJsxText(node)) check(node, node.text)
      if (ts.isJsxExpression(node) && node.expression && !ts.isJsxAttribute(node.parent)) expression(node.expression)
      if (!ts.isJsxAttribute(node) || !attributes.has(node.name.getText()) || !node.initializer) return
      if (ts.isStringLiteral(node.initializer)) check(node, node.initializer.text)
      if (ts.isJsxExpression(node.initializer) && node.initializer.expression) expression(node.initializer.expression)
    })
  }
  expect(violations).toEqual([])
})
