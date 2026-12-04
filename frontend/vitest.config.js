import { defineConfig } from 'vitest/config'
import react from '@vitejs/plugin-react'

export default defineConfig({
  plugins: [react()],
  test: {
    environment: 'jsdom',
    setupFiles: ['./src/test/setup.ts'],
    globals: true,
    // Load-proof (register D180): under a busy machine (a build beside the run) the 5 s default expired on
    // tests that pass alone. A failing test still fails; it only waits longer to say so.
    testTimeout: 30000,
    hookTimeout: 30000,
  },
})
