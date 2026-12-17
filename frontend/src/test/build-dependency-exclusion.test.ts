import { expect, it, vi } from 'vitest'
import { buildDependencyExclusion } from '../../vite.config.js'

it.each(['braces', 'chokidar', 'fast-glob', 'micromatch', 'tailwindcss', '@tailwindcss/postcss', '@tailwindcss/node', '@tailwindcss/oxide', 'postcss', 'lightningcss', 'source-map-js'])('rejects %s in browser modules', name => {
  const context = { getModuleIds: () => [`/build/node_modules/${name}/index.js`],
    error: (message: string) => { throw new Error(message) }, emitFile: vi.fn() }
  expect(() => buildDependencyExclusion().generateBundle.call(context)).toThrow('Build-only dependency')
  expect(context.emitFile).not.toHaveBeenCalled()
})
it('emits build evidence for application modules only', () => {
  const context = { getModuleIds: () => ['/src/main.tsx'], error: vi.fn(), emitFile: vi.fn() }
  buildDependencyExclusion().generateBundle.call(context, {}, {})
  expect(context.emitFile).toHaveBeenCalledWith(expect.objectContaining({
    source: JSON.stringify({ status: 'pass', checked_modules: 1, forbidden_modules: 0 }),
  }))
})

it('allows dynamic catalogues but rejects one reached through a static shared chunk', () => {
  const context = { getModuleIds: () => [], error: (message: string) => { throw new Error(message) }, emitFile: vi.fn() }
  const bundle = {
    entry: { type: 'chunk', isEntry: true, modules: { '/src/i18n/en.json': {} }, imports: ['shared'], dynamicImports: ['de'] },
    shared: { type: 'chunk', modules: {}, imports: [] as string[] },
    de: { type: 'chunk', modules: { '/src/i18n/de.json': {} }, imports: [] },
  }
  const check = () => buildDependencyExclusion().generateBundle.call(context, {}, bundle)
  expect(check).not.toThrow()
  bundle.shared.imports.push('de')
  expect(check).toThrow('Unexpected startup language catalogue')
})
