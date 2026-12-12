import { defineConfig } from 'playwright/test'

function localOrigin(name: string): string {
  const value = process.env[name]
  if (!value)
    throw new Error(`${name} must identify the isolated production scenario`)
  const url = new URL(value)
  if (
    url.protocol !== 'http:' ||
    !['localhost', '127.0.0.1', '[::1]'].includes(url.hostname) ||
    url.username ||
    url.password ||
    url.pathname !== '/' ||
    url.search ||
    url.hash
  ) {
    throw new Error(`${name} must be a loopback HTTP origin`)
  }
  return url.origin
}

if (process.env.KNICKSIQ_LIVE_E2E !== '1') {
  throw new Error('Production browser coverage requires KNICKSIQ_LIVE_E2E=1')
}
const baseURL = localOrigin('PLAYWRIGHT_BASE_URL')
localOrigin('KNICKSIQ_LIVE_API_URL')
if (!process.env.PLAYWRIGHT_JSON_OUTPUT_FILE) {
  throw new Error(
    'PLAYWRIGHT_JSON_OUTPUT_FILE must select the evidence artifact'
  )
}

export default defineConfig({
  testDir: './e2e',
  testMatch: 'production-live.spec.ts',
  fullyParallel: false,
  workers: 1,
  retries: 0,
  timeout: 45_000,
  forbidOnly: true,
  reporter: [['list'], ['json']],
  use: {
    baseURL,
    browserName: 'chromium',
    trace: 'retain-on-failure',
    screenshot: 'only-on-failure',
    video: 'retain-on-failure',
  },
})
