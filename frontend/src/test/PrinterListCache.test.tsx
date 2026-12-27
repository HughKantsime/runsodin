import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { cleanup, fireEvent, render, screen, waitFor } from '@testing-library/react'
import ts from 'typescript'
import { afterEach, expect, it, vi } from 'vitest'
import ModelSearchFilters from '../components/models/ModelSearchFilters'
import Profiles from '../pages/models/Profiles'

vi.mock('../api', () => ({
  printers: {
    list: async (activeOnly = false) => [
      { id: 1, name: 'Bench', model: 'P1S', is_active: true },
      { id: 2, name: 'Spare', model: 'X1C', is_active: false },
    ].filter(p => !activeOnly || p.is_active),
  },
  profilesApi: { list: async () => ({ profiles: [], total: 0 }) },
}))
vi.mock('../permissions', () => ({ getCurrentUser: () => null, canDo: () => false }))
afterEach(cleanup)

it.each(['filters', 'profiles'])('keeps fresh printer lists separate when opening %s first', async first => {
  const client = new QueryClient({ defaultOptions: { queries: { staleTime: 30_000, retry: false } } })
  async function filters() {
    const view = render(<QueryClientProvider client={client}>
      <ModelSearchFilters value={{}} onChange={vi.fn()} resultCount={null} />
    </QueryClientProvider>)
    fireEvent.click(screen.getByRole('button', { name: 'Filters' }))
    await screen.findByRole('option', { name: 'Bench' })
    expect(screen.queryByRole('option', { name: 'Spare' })).toBeNull()
    view.unmount()
  }
  async function profiles() {
    const view = render(<QueryClientProvider client={client}><Profiles /></QueryClientProvider>)
    await waitFor(() => expect(Array.from(
      view.container.querySelectorAll<HTMLOptionElement>('#profile-printer-models option'), option => option.value,
    )).toEqual(['P1S', 'X1C']))
    view.unmount()
  }
  for (const open of first === 'filters' ? [filters, profiles] : [profiles, filters]) await open()
  client.clear()
})

it('keys printer list queries by their active-only argument', () => {
  const violations: string[] = []
  const sources = ts.sys.readDirectory('src', ['.ts', '.tsx', '.js', '.jsx'], ['**/*.test.*', '**/*.spec.*'])
  for (const path of sources) {
    const text = ts.sys.readFile(path)
    if (!text?.includes('useQuery') || !text.includes('printers')) continue
    const file = ts.createSourceFile(path, text, ts.ScriptTarget.Latest, true)
    const names = new Set(['printers', 'printersApi'])
    function visit(node: ts.Node) {
      if (ts.isImportSpecifier(node) && node.propertyName?.text === 'printers') names.add(node.name.text)
      if (ts.isCallExpression(node) && ts.isPropertyAccessExpression(node.expression)
        && node.expression.name.text === 'list' && names.has(node.expression.expression.getText())) {
        const query = ts.findAncestor(node, (n): n is ts.CallExpression =>
          ts.isCallExpression(n) && n.expression.getText() === 'useQuery')
        const options = query?.arguments[0]
        if (options && ts.isObjectLiteralExpression(options)) {
          const key = options.properties.find(p => p.name?.getText() === 'queryKey')
          const array = key && ts.isPropertyAssignment(key) && key.initializer
          const [root, scope] = array && ts.isArrayLiteralExpression(array) ? array.elements : []
          const active = root && ts.isStringLiteral(root) && root.text === 'printers'
            && scope && ts.isStringLiteral(scope) && scope.text === 'active'
          if (!!active !== (node.arguments[0]?.kind === ts.SyntaxKind.TrueKeyword)) {
            violations.push(path + ' ' + node.getText() + ' ' + key?.getText())
          }
        }
      }
      ts.forEachChild(node, visit)
    }
    visit(file)
  }
  expect(violations).toEqual([])
})
