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
  'pages/jobs/Jobs.tsx',
  'components/jobs/JobRow.tsx',
  'components/jobs/JobTableHeader.tsx',
  'components/jobs/RecentlyCompleted.tsx',
  'components/jobs/JobNoStart.tsx',
  'components/jobs/StopPrintLink.tsx',
  'components/jobs/PrintOutcomePrompt.tsx',
  'pages/dashboard/Dashboard.tsx',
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
      if (key && ts.isStringLiteralLike(key)) used.add(key.text)
    })
  }
  const defined = new Set(keys.map(key => key.replace(plural, '')))
  expect([...used].filter(key => !defined.has(key))).toEqual([])
  // The original catalog ended here and includes unused keys for future screens.
  const added = keys.slice(keys.indexOf('time.remaining') + 1)
  expect(added.filter(key => !used.has(key.replace(plural, '')))).toEqual([])
})

// Theme names, hardware abbreviations, priority prefix and the close glyph.
const exceptions = new Set(['Classic', 'Foundry', 'Fjord', 'Education', 'AMS', 'HMS', 'P', '°C', '&times;',
  'Bambu', 'Moonraker', 'PrusaLink', 'Elegoo', 'Anycubic LAN', 'OctoPrint', 'Ultimaker'])
const attributes = new Set(['aria-label', 'aria-valuetext', 'title', 'placeholder', 'alt', 'label', 'description', 'subtitle', 'message', 'confirmText', 'submitLabel', 'cancelText', 'closeLabel', 'clearLabel'])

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
      if (ts.isJsxText(node)) check(node, node.text)
      if (ts.isJsxExpression(node) && node.expression && !ts.isJsxAttribute(node.parent)) expression(node.expression)
      if (!ts.isJsxAttribute(node) || !attributes.has(node.name.getText()) || !node.initializer) return
      if (ts.isStringLiteral(node.initializer)) check(node, node.initializer.text)
      if (ts.isJsxExpression(node.initializer) && node.initializer.expression) expression(node.initializer.expression)
    })
  }
  expect(violations).toEqual([])
})
