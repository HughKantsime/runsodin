import '../test/preloadLocales'
import ts from 'typescript'
import { expect, it } from 'vitest'
import { translator } from './translate'
import { waitingLine } from '../components/jobs/waitingLine'
import { displayName } from '../utils/displayName'
import { getShortName, slotFullName } from '../utils/shared'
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
  ...['jobs', 'orders'].flatMap(domain => ['pages', 'components'].flatMap(folder =>
    ts.sys.readDirectory('src/' + folder + '/' + domain, ['.tsx', '.ts'], ['**/*.test.*']).map(file => file.slice(4)))),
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
