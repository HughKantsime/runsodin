import { defineConfig } from 'vite'
import react from '@vitejs/plugin-react'
import { visualizer } from 'rollup-plugin-visualizer'
import swaggerPath from 'swagger-ui-dist/absolute-path.js'
import fs from 'fs'
import path from 'path'

const version = fs.readFileSync(path.resolve(__dirname, '../VERSION'), 'utf-8').trim()

export function buildDependencyExclusion() {
  return {
    name: 'exclude-build-only-dependencies',
    generateBundle(_options, bundle) {
      const modules = [...this.getModuleIds()]
      if (modules.some(id => /node_modules\/(braces|chokidar|fast-glob|micromatch|tailwindcss|@tailwindcss\/[^/]+|postcss|lightningcss|source-map-js)\//.test(id.replaceAll('\\', '/')))) {
        this.error('Build-only dependency entered the browser bundle')
      }
      // Follow static imports only. A shared chunk can also pull a catalogue into startup.
      const initial = new Set(Object.values(bundle).filter(file => file.isEntry))
      for (const chunk of initial) {
        for (const id of Object.keys(chunk.modules)) {
          if (/\/src\/i18n\/(?!en\.json$)[^/]+\.json$/.test(id.replaceAll('\\', '/'))) {
            this.error(`Unexpected startup language catalogue: ${id}`)
          }
        }
        for (const file of chunk.imports) {
          if (bundle[file]?.type === 'chunk') initial.add(bundle[file])
        }
      }
      this.emitFile({ type: 'asset', fileName: 'build-dependency-exclusion.json',
        source: JSON.stringify({ status: 'pass', checked_modules: modules.length, forbidden_modules: 0 }) })
    },
  }
}

function apiDocsAssets() {
  return {
    name: 'api-docs-assets',
    apply: 'build',
    generateBundle() {
      const dir = swaggerPath()
      for (const name of ['swagger-ui-bundle.js', 'swagger-ui.css', 'swagger-ui-bundle.js.LICENSE.txt', 'LICENSE', 'NOTICE']) {
        this.emitFile({ type: 'asset', fileName: 'assets/api-docs/' + name,
          source: fs.readFileSync(path.join(dir, name)) })
      }
      this.emitFile({ type: 'asset', fileName: 'assets/api-docs/init.js',
        source: fs.readFileSync(path.resolve(__dirname, 'api-docs-init.js')) })
    },
  }
}

export default defineConfig({
  plugins: [
    react(),
    buildDependencyExclusion(),
    apiDocsAssets(),
    process.env.ANALYZE &&
      visualizer({
        filename: 'dist/stats.html',
        open: false,
        gzipSize: true,
        brotliSize: true,
      }),
  ].filter(Boolean),
  define: {
    __APP_VERSION__: JSON.stringify(version),
  },
  server: {
    port: 3000,
    allowedHosts: ['odin.subsystem.app'],
    proxy: {
      '/static': {
        target: 'http://127.0.0.1:8000',
        changeOrigin: true,
      },
      '/api': {
        target: 'http://127.0.0.1:8000',
        changeOrigin: true,
      },
      '/health': {
        target: 'http://127.0.0.1:8000',
        changeOrigin: true,
      },
    },
  },
})
