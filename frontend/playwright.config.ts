import { defineConfig, devices } from '@playwright/test'

export default defineConfig({
  testDir: './tests/e2e',
  fullyParallel: false,
  workers: 1,
  retries: 0,
  timeout: 90_000,
  expect: { timeout: 15_000 },
  outputDir: './test-results',
  reporter: [['list'], ['html', { open: 'never' }]],
  use: {
    ...devices['Desktop Chrome'],
    baseURL: process.env.E2E_BASE_URL || 'http://127.0.0.1:8080',
    viewport: { width: 1440, height: 1050 },
    headless: true,
    actionTimeout: 15_000,
    navigationTimeout: 20_000,
    launchOptions: process.env.E2E_CHROMIUM_PATH ? { executablePath: process.env.E2E_CHROMIUM_PATH } : {},
    screenshot: 'only-on-failure',
    // Auth requests contain temporary test passwords; do not persist traces or videos.
    trace: 'off',
    video: 'off',
  },
})
