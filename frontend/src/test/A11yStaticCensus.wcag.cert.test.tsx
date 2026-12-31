// Cert F / cluster D — F12-12.7-03/-04/-06/-07 census of the CURRENT source (TypeScript AST, not string grep),
// paired with real renders of the shared Modal. The rendered-page evidence lives in
// tests/test_contracts/test_cert_F_D_wcag_browser.py (built bundle in Chromium against a real server).
// Receipt: artifacts/application-certification/cert-F/D-a11y-static-census.json
// @vitest-environment jsdom
// @ts-ignore -- node built-ins under vitest; the frontend tsconfig ships no @types/node
import fs from 'node:fs'
// @ts-ignore -- as above
import path from 'node:path'
import ts from 'typescript'
import postcss from 'postcss'
import { cleanup, render, screen } from '@testing-library/react'
import { afterEach, expect, it } from 'vitest'
import Modal from '../components/ui/Modal'

declare const __dirname: string  // provided by vitest (node)
const SRC = path.resolve(__dirname, '..')
const RECEIPT = path.resolve(SRC, '../../artifacts/application-certification/cert-F/D-a11y-static-census.json')

type Btn = { file: string; line: number; aria: string | null; title: boolean; labelledby: boolean }
type Census = {
  bareAdminButtons: string[]
  buttonClasses: { name: string; file: string; line: number }[]
  iconButtons: Btn[]; modalUsages: { file: string; line: number; alert: boolean }[]
  roleDialogs: { file: string; line: number; role: string }[]; overlaysWithoutDialog: { file: string; line: number }[]
  th: { file: string; line: number; scope: string | null }[]; progressbars: { file: string; line: number }[]
}

function walk(dir: string, out: string[] = []) {
  for (const f of fs.readdirSync(dir)) {
    const p = path.join(dir, f)
    if (fs.statSync(p).isDirectory()) walk(p, out)
    else if (/\.(tsx|jsx)$/.test(f) && !/\.test\.|\.cert\./.test(f)) out.push(p)
  }
  return out
}

function census(): Census {
  const c: Census = { bareAdminButtons: [], buttonClasses: [], iconButtons: [], modalUsages: [], roleDialogs: [], overlaysWithoutDialog: [], th: [], progressbars: [] }
  for (const file of walk(SRC)) {
    const sf = ts.createSourceFile(file, fs.readFileSync(file, 'utf8'), ts.ScriptTarget.Latest, true, ts.ScriptKind.TSX)
    const rel = path.relative(SRC, file)
    const icons = new Set<string>()
    for (const st of sf.statements) {
      if (ts.isImportDeclaration(st) && /lucide-react/.test(st.moduleSpecifier.getText()) && st.importClause?.namedBindings
        && ts.isNamedImports(st.importClause.namedBindings)) st.importClause.namedBindings.elements.forEach(e => icons.add(e.name.text))
    }
    const line = (n: ts.Node) => sf.getLineAndCharacterOfPosition(n.getStart()).line + 1
    const open = (n: ts.JsxElement | ts.JsxSelfClosingElement) => (ts.isJsxElement(n) ? n.openingElement : n)
    const tag = (n: ts.JsxElement | ts.JsxSelfClosingElement) => open(n).tagName.getText()
    const attrs = (n: ts.JsxElement | ts.JsxSelfClosingElement) => {
      const m: Record<string, string | true> = {}
      for (const a of open(n).attributes.properties) if (ts.isJsxAttribute(a)) {
        const v = a.initializer
        m[a.name.getText()] = !v ? true : ts.isStringLiteral(v) ? v.text : v.getText()
      }
      return m
    }
    const isIcon = (n: ts.Node): boolean => (ts.isJsxSelfClosingElement(n) || ts.isJsxElement(n)) && (icons.has(tag(n)) || /Icon$/.test(tag(n)))
    // 'icon' => only icons; 'empty' => renders nothing; 'other' => text or other content
    const kind = (n: ts.Node): 'icon' | 'empty' | 'other' => {
      if (ts.isJsxText(n)) return n.getText().trim() ? 'other' : 'empty'
      if (isIcon(n)) return 'icon'
      if (ts.isJsxFragment(n)) return kids(n.children)
      if (ts.isJsxElement(n) || ts.isJsxSelfClosingElement(n)) return 'other'
      if (ts.isJsxExpression(n)) return n.expression ? kind(n.expression) : 'empty'
      if (ts.isParenthesizedExpression(n)) return kind(n.expression)
      if (ts.isConditionalExpression(n)) {
        const a = kind(n.whenTrue), b = kind(n.whenFalse)
        return a === 'other' || b === 'other' ? 'other' : a === 'icon' || b === 'icon' ? 'icon' : 'empty'
      }
      if (ts.isBinaryExpression(n) && n.operatorToken.kind === ts.SyntaxKind.AmpersandAmpersandToken) return kind(n.right) === 'other' ? 'other' : kind(n.right)
      if (n.kind === ts.SyntaxKind.NullKeyword || n.kind === ts.SyntaxKind.FalseKeyword) return 'empty'
      return 'other'
    }
    const kids = (ch: ts.NodeArray<ts.JsxChild>): 'icon' | 'empty' | 'other' => {
      let icon = false
      for (const k of ch) { const r = kind(k); if (r === 'other') return 'other'; if (r === 'icon') icon = true }
      return icon ? 'icon' : 'empty'
    }
    const visit = (n: ts.Node) => {
      if (ts.isJsxElement(n) || ts.isJsxSelfClosingElement(n)) {
        const t = tag(n), a = attrs(n), children = ts.isJsxElement(n) ? n.children : undefined
        const content = children ? kids(children) : 'empty'
        if ((t === 'button' && content === 'icon') || (t === 'Button' && (content === 'icon' || (content === 'empty' && a.icon))))
          c.iconButtons.push({ file: rel, line: line(n), aria: 'aria-label' in a ? String(a['aria-label']) : null,
            title: 'title' in a, labelledby: 'aria-labelledby' in a })
        if (t === 'button' && rel.startsWith('components/admin/') && !('className' in a))
          c.bareAdminButtons.push(`${rel}:${line(n)}`)
        if (t === 'Modal') c.modalUsages.push({ file: rel, line: line(n), alert: 'alert' in a })
        if (typeof a.role === 'string' && /dialog/.test(a.role)) c.roleDialogs.push({ file: rel, line: line(n), role: a.role })
        const cls = typeof a.className === 'string' ? a.className : ''
        if (['button', 'Button', 'a', 'Link', 'input'].includes(t) && cls.includes('btn')) {
          const attr = open(n).attributes.properties.find(p => ts.isJsxAttribute(p) && p.name.getText() === 'className')
          const collect = (node: ts.Node) => {
            if (ts.isStringLiteralLike(node) || ts.isTemplateLiteralToken(node)) {
              for (const name of node.text.split(/\s+/).filter(token => /^btn[\w-]*$/.test(token))) {
                c.buttonClasses.push({ name, file: rel, line: line(n) })
              }
            } else ts.forEachChild(node, collect)
          }
          if (attr) collect(attr)
        }
        if (t === 'div' && /fixed inset-0/.test(cls) && !a.role && !/role=\{?["'](alert)?dialog/.test(n.getText()) && rel !== 'components/ui/Modal.tsx')
          c.overlaysWithoutDialog.push({ file: rel, line: line(n) })
        if (t === 'th') c.th.push({ file: rel, line: line(n), scope: typeof a.scope === 'string' ? a.scope : null })
        if (a.role === 'progressbar') c.progressbars.push({ file: rel, line: line(n) })
      }
      ts.forEachChild(n, visit)
    }
    visit(sf)
  }
  return c
}

const C = census()
const summary = {
  icon_only_buttons: C.iconButtons.length,
  icon_only_with_aria_label: C.iconButtons.filter(b => b.aria !== null).length,
  icon_only_title_only: C.iconButtons.filter(b => b.aria === null && b.title).length,
  icon_only_unnamed: C.iconButtons.filter(b => b.aria === null && !b.title && !b.labelledby).map(b => `${b.file}:${b.line}`),
  shared_modal_call_sites: C.modalUsages.length,
  shared_modal_alertdialog_call_sites: C.modalUsages.filter(m => m.alert).length,
  custom_dialog_role_elements: C.roleDialogs.filter(d => d.file !== 'components/ui/Modal.tsx').map(d => `${d.file}:${d.line} ${d.role}`),
  overlays_without_dialog_role: C.overlaysWithoutDialog.map(o => `${o.file}:${o.line}`),
  th_total: C.th.length, th_scope_col: C.th.filter(t => t.scope === 'col').length,
  th_scope_col_files: [...new Set(C.th.filter(t => t.scope === 'col').map(t => t.file))],
  progressbar_role_elements: C.progressbars.map(p => `${p.file}:${p.line}`),
}
fs.mkdirSync(path.dirname(RECEIPT), { recursive: true })
fs.writeFileSync(RECEIPT, JSON.stringify(summary, null, 1))
afterEach(cleanup)

it('every native admin button has a className', () => {
  expect(C.bareAdminButtons).toEqual([])
})

it('every btn-prefixed class named on a control is defined', () => {
  const defined = new Set<string>()
  for (const file of fs.readdirSync(SRC, { recursive: true })) {
    if (typeof file !== 'string' || !file.endsWith('.css')) continue
    const sheet = postcss.parse(fs.readFileSync(path.join(SRC, file), 'utf8'))
    sheet.walkRules(rule => {
      for (const match of rule.selector.matchAll(/\.(btn[\w-]*)\b/g)) defined.add(match[1])
    })
    sheet.walkAtRules('utility', rule => { defined.add(rule.params) })
  }
  expect(C.buttonClasses.filter(hit => !defined.has(hit.name))).toEqual([])
})

it('F12-12.7-03 census: at least 50 icon-only buttons carry aria-label (exact count in receipt)', () => {
  expect(summary.icon_only_with_aria_label).toBeGreaterThanOrEqual(50)
  // 2.2.0 phone pass: four more named icon-only buttons (header search, phone sheet and stray pop-up close buttons).
  // Design pass: two became labelled buttons (Schedule print on the model card, Dispatch on the job row).
  // 2.2.0 release merge: two more named icon-only buttons come in with the other 2.2.0 branches.
  // Attended hours adds three labeled removal buttons and the quick-visit close button.
  // The license picker adds two named controls for moving a choice up or down.
  // Nine job row actions now include visible text on desktop.
  expect(summary.icon_only_with_aria_label).toBe(109)
})

it('F12-12.7-03 census: every icon-only button has an accessible name (aria-label, aria-labelledby or title)', () => {
  expect(summary.icon_only_unnamed).toEqual([])
})

it('F12-12.7-04 census: dialog-role modal surfaces include the current shared and custom dialogs', () => {
  // Square stock send confirmation adds one shared, focus-trapped Modal; 2.0.13 adds
  // dispatch-recovery confirmation, roll receiving and QR label Modals.
  // 2.0.24 adds the bulk shelf receiving Modal.
  // Marking a cancelled print as failed adds one shared, named Modal.
  // 2.3.0 disclosures use the shared named, focus-trapped, Escape-dismissable Modal.
  const disclosures = [
    'components/orders/ReviewStockAddition.tsx', // Review a starting count
    'components/orders/SquareInventory.tsx', // Set or change the starting count
    'components/admin/PowerCircuits.tsx', // Add or edit a circuit
    'components/printers/TVDisplayLink.tsx', // Create and copy a wall display link
    'components/jobs/LibraryFolderPicker.tsx', // Choose a file from a mounted folder
    'components/printers/PowerBlockerCard.tsx', // Confirm a smart plug check
    'components/jobs/PrintOutcomePrompt.tsx', // Reject a completed print
    'components/jobs/ManualRun.tsx', // Start or complete a job by hand
    'components/jobs/JobNoStart.tsx', // Confirm a start attempt did not begin
    'components/ui/ExpandableNote.tsx', // Full note
    'components/foundry/PrinterCard.tsx', // Filaments
    'components/inventory/SpoolmanImportModal.tsx', // Spoolman import
    'components/inventory/SpoolCard.tsx', // Filament name
    'components/printers/PlateCleared.tsx', // Plate-clear confirmation
    'components/printers/SkipObjectsDialog.tsx', // Running print object selection
    'components/admin/CustomFieldsSettings.tsx', // Custom fields create/edit/delete dialog
    'components/orders/PackByScan.tsx', // Pack pieces for this order
    'components/jobs/PieceSerials.tsx', // Print serial labels
    'components/inventory/FindByTagModal.tsx', // Find spool by hardware tag dialog
  ]
  // The printer reservation editor and details share the existing named, focus-trapped drawer.
  expect(fs.readFileSync(path.join(SRC, 'components/jobs/ReservationLane.tsx'), 'utf8')).toContain('<DetailDrawer open onClose={close} title=')
  // General reuses the shared confirmation alert, which owns the Modal call site.
  expect(fs.readFileSync(path.join(SRC, 'components/admin/GeneralTab.tsx'), 'utf8')).toContain('<ConfirmModal open={confirmSending}')
  const settlementDialogs = ['pages/archives/FilamentSettlement.tsx', 'pages/archives/FilamentShortfall.tsx', 'pages/archives/MoveFilamentShortfall.tsx', 'components/orders/SettleStockAddition.tsx']
  for (const file of [...disclosures, ...settlementDialogs]) {
    expect(C.modalUsages.filter(modal => modal.file === file)).toEqual([
      { file, line: expect.any(Number), alert: false },
    ])
  }
  const powerCut = 'components/printers/PowerCutDialog.tsx'
  expect(C.modalUsages.filter(modal => modal.file === powerCut)).toEqual([{ file: powerCut, line: expect.any(Number), alert: true }])
  const removeFolder = 'components/admin/LibraryFolders.tsx'
  expect(C.modalUsages.filter(modal => modal.file === removeFolder)).toEqual([{ file: removeFolder, line: expect.any(Number), alert: true }])
  expect(summary.shared_modal_call_sites).toBe(42 + disclosures.length + settlementDialogs.length)
  expect(summary.shared_modal_alertdialog_call_sites).toBe(5)
  // Super Admin restore adds one named, focus-trapped confirmation dialog.
  // 20 static role="dialog", 1 alertdialog (SystemTab) and DetailDrawer's role that is 'dialog' while open.
  // 2.2.0 release merge: the model plates panel and the Vigil pending-review panel are two more named dialogs.
  expect(summary.custom_dialog_role_elements).toHaveLength(24)
  const dialogOnly = summary.custom_dialog_role_elements.filter(d => d.endsWith(' dialog')).length
  expect(dialogOnly).toBe(22)
  expect(summary.shared_modal_call_sites - summary.shared_modal_alertdialog_call_sites + dialogOnly).toBe(82)
  expect(summary.shared_modal_call_sites - summary.shared_modal_alertdialog_call_sites + dialogOnly).not.toBe(17)
})

it('F12-12.7-04 real shared Modal renders a named aria-modal dialog / alertdialog', () => {
  render(<Modal isOpen onClose={() => {}} title="Cert dialog"><p>body</p></Modal>)
  expect(screen.getByRole('dialog', { name: 'Cert dialog' })).toHaveAttribute('aria-modal', 'true')
  cleanup()
  render(<Modal isOpen onClose={() => {}} title="Cert alert" alert><p>body</p></Modal>)
  expect(screen.getByRole('alertdialog', { name: 'Cert alert' })).toHaveAttribute('aria-modal', 'true')
})

it('F12-12.7-06 census: scope="col" exists on a majority of table headers', () => {
  // Merged tree: cert-fix-D's Analytics failure tables add 8 scoped headers.
  // The Analytics cost per print table adds 6 scoped headers.
  // The archive material column adds one scoped header.
  // Spoolman import adds four scoped column headers.
  // Electricity bands share one mapped, scoped header element.
  // Order print progress adds five scoped column headers and one model row header.
  // Filament demand adds one mapped column header and one material row header.
  // Consumables, Print Log and Utilization now scope 7, 7 and 6 existing columns.
  // Education Reports scopes 5 resource columns and 12 user columns.
  // The inventory reorder table now scopes its mapped column header.
  // Archive list and comparison now scope 11 more column headers.
  // The Orders table scopes its eight existing columns.
  // The plate layout lists the object, copy number and rotation.
  // Maintenance scopes five task template columns and eight history columns.
  // Audit Log scopes its four existing column headers.
  expect(summary.th_scope_col).toBe(113)
  // 2.0.13 adds one unscoped header (inventory reorder table).
  // Bulk receiving adds one mapped header element. Foundry adds one mapped column header and one row header.
  // 2.3.0: the readable audit log shows one "What happened" column where four raw columns were.
  // Maintenance combines its intervals in one column.
  expect(summary.th_total).toBe(145)
  expect(summary.th_scope_col * 2).toBeGreaterThan(summary.th_total)
  expect(summary.th_scope_col_files).toEqual(['components/admin/ChargebackReport.tsx', 'components/admin/EnergyTariffSetting.tsx', 'components/foundry/PrinterRows.tsx', 'components/inventory/FilamentDemand.tsx', 'components/inventory/SpoolmanImportModal.tsx', 'components/inventory/StockReliability.tsx', 'components/jobs/JobTableHeader.tsx',
    'components/orders/OrderOwed.tsx', 'components/orders/OrderTable.tsx', 'pages/admin/AuditLogs.tsx', 'pages/analytics/Analytics.tsx', 'pages/analytics/CostPerPrint.tsx',
    'pages/analytics/EducationReports.tsx', 'pages/analytics/PrintLog.tsx', 'pages/analytics/Utilization.tsx', 'pages/archives/Archives.tsx', 'pages/inventory/Consumables.tsx', 'pages/models/PlatePlans.tsx',
    'pages/printers/Maintenance.tsx'])
})

it('F12-12.7-07 census: role="progressbar" is on every progress-style bar', () => {
  expect(summary.progressbar_role_elements.map(p => p.split(':')[0]).sort()).toEqual([
    'components/foundry/PrinterCard.tsx', 'components/jobs/TimelineJobDetail.tsx', 'components/orders/OrderModals.tsx', 'components/printers/PrintProgress.tsx',
    // The tour (and its progress bar) was replaced by the dashboard Getting started checklist.
    'components/ui/ProgressBar.tsx', 'pages/dashboard/Overlay.tsx',
    'pages/dashboard/TVDashboard.tsx', 'pages/jobs/Upload.tsx',
  ])
})
