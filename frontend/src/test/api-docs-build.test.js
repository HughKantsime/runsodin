// @vitest-environment node
import { readFileSync } from 'node:fs'
import { build } from 'vite'
import { expect, it } from 'vitest'
import config from '../../vite.config.js'

async function buildApp(withViewer) {
  const result = await build({
    ...config, configFile: false, envFile: false, logLevel: 'error',
    plugins: config.plugins?.filter(plugin => withViewer || plugin.name !== 'api-docs-assets'),
    build: { write: false },
  })
  if (Array.isArray(result) || !('output' in result)) throw new Error('Expected a single web build')
  return result.output
}

it('ships the offline viewer separately from the app and its preloads', async () => {
  const output = await buildApp(true)
  const prefix = 'assets/api-docs/'
  const files = ['swagger-ui-bundle.js', 'swagger-ui.css', 'swagger-ui-bundle.js.LICENSE.txt', 'LICENSE', 'NOTICE', 'init.js']
  const docs = output.filter(item => item.fileName.startsWith(prefix))
  expect(docs.map(item => item.fileName.slice(prefix.length)).sort()).toEqual(files.sort())
  for (const item of docs) {
    if (item.type !== 'asset') throw new Error('Viewer must be a standalone asset')
    const name = item.fileName.slice(prefix.length)
    const original = name === 'init.js' ? 'api-docs-init.js' : 'node_modules/swagger-ui-dist/' + name
    expect(Buffer.from(item.source).equals(readFileSync(original))).toBe(true)
  }
  const baseline = await buildApp(false)
  const entry = items => items.find(item => item.type === 'chunk' && item.isEntry)
  expect(entry(output)?.fileName).toMatch(/^assets\/index-.*\.js$/)
  expect(entry(output)?.fileName).toBe(entry(baseline)?.fileName)
  for (const item of output) {
    if (item.type === 'chunk') {
      expect(item.moduleIds.some(id => id.includes('swagger-ui-dist'))).toBe(false)
      expect(item.code).not.toMatch(/SwaggerUIBundle|assets\/api-docs\//)
    } else if (item.fileName === 'index.html') {
      expect(String(item.source)).not.toMatch(/swagger-ui|api-docs/)
    }
  }
}, 120000)
