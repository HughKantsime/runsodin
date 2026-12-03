// @ts-ignore -- Vitest runs on Node. The browser tsconfig has no Node types.
import { readFile } from 'node:fs/promises'
// @ts-ignore -- same Node-only test dependency
import { resolve } from 'node:path'
import { chromium } from '@playwright/test'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { render, cleanup, fireEvent, screen } from '@testing-library/react'
import { MemoryRouter } from 'react-router-dom'
import postcss from 'postcss'
import tailwind from '@tailwindcss/postcss'
import { afterEach, expect, it, vi } from 'vitest'
import ConnectSlicer from './ConnectSlicer'
import type { User } from '../../types'
import { apiTokens } from '../../api'
import { slicers } from './slicerConnection'

vi.mock('../../api', () => ({ apiTokens: { create: vi.fn() }, education: { capabilities: vi.fn() }, printers: { list: vi.fn() } }))
vi.mock('../../permissions', () => ({ canDo: () => true }))
vi.mock('../../LicenseContext', () => ({ useLicense: () => ({ valid: true, tier: 'community' }) }))

declare const process: { env: { ODIN_BROWSER_RENDER?: string } }

afterEach(() => { cleanup(); vi.unstubAllGlobals() })

// Same offline browser opt-in as PhoneWidthFixes.render.test.tsx. jsdom has no layout engine.
it.skipIf(process.env.ODIN_BROWSER_RENDER !== '1')('fits every slicer at 390px in light and dark themes', async () => {
  vi.stubGlobal('matchMedia', (query: string) => ({ matches: query === '(max-width: 639px)' }))
  const key = 'example'.repeat(12)
  vi.mocked(apiTokens.create).mockResolvedValue({ id: 9, token: key } as any)
  const from = resolve('src/index.css')
  const { css } = await postcss([tailwind()]).process(await readFile(from, 'utf8'), { from })
  const browser = await chromium.launch()
  try {
    const page = await browser.newPage({ viewport: { width: 390, height: 844 } })
    await page.route('**/*', route => route.abort())
    for (const slicer of slicers) {
      const { container, unmount } = render(<QueryClientProvider client={new QueryClient()}><MemoryRouter>
        <ConnectSlicer user={{ id: 5, role: 'viewer' } as User} />
      </MemoryRouter></QueryClientProvider>)
      fireEvent.change(screen.getByLabelText('Slicer'), { target: { value: slicer } })
      for (const state of slicer === 'Cura' ? ['instructions'] : ['form', 'created']) {
        if (state === 'created') {
          fireEvent.click(screen.getByRole('button', { name: 'Create slicer key' }))
          await screen.findByText(key)
        }
        for (const theme of ['dark', 'light']) {
          await page.setContent(`<!doctype html><html class="${theme}" data-theme-family="${theme === 'light' ? 'classic' : 'foundry'}"><head><style>${css}</style></head><body>${container.innerHTML}</body></html>`)
          expect(await page.getByRole('heading', { name: 'Set up ' + slicer }).isVisible()).toBe(true)
          expect(await page.getByRole('button', { name: 'Create slicer key' }).count()).toBe(state === 'form' ? 1 : 0)
          if (state === 'created') expect(await page.getByText(key).isVisible()).toBe(true)
          expect(await page.evaluate(() => document.documentElement.scrollWidth)).toBeLessThanOrEqual(390)
        }
      }
      unmount()
    }
  } finally { await browser.close() }
}, 30000)
