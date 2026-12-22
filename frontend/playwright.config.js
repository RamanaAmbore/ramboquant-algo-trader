import { defineConfig } from '@playwright/test';

export default defineConfig({
  testDir: './e2e',
  // *.live.spec.js mutate real dev-backend state and need a live API: excluded
  // from the default run, the affected gate and smoke. Run via `npm run test:e2e:live`
  // (playwright.live.config.js lifts this ignore).
  testIgnore: ['**/*.live.spec.js'],
  fullyParallel: true,
  forbidOnly: !!process.env.CI,
  retries: process.env.CI ? 2 : 0,
  workers: process.env.CI ? 1 : undefined,
  reporter: process.env.CI ? 'github' : 'list',
  // globalSetup runs once before all tests — fetches auth token via API,
  // caches it to e2e/.auth/state.json. loginAsAdmin reuses this cached token
  // to bypass the /signin form, eliminating N×3 concurrent rate-limit hits
  // when fullyParallel=true + 3 viewport projects.
  globalSetup: './e2e/global-setup.js',
  // Default per-test timeout. beforeAll hooks with loginAsAdmin + slow
  // dev-server pages (SSE keeps networkidle busy) need headroom beyond 30 s.
  timeout: 90_000,

  use: {
    baseURL: process.env.PLAYWRIGHT_BASE_URL || 'http://localhost:5174',
    headless: true,
    trace: 'retain-on-failure',
    screenshot: 'only-on-failure',
    video: 'retain-on-failure',
  },

  // Three viewport projects — every spec runs against all three by
  // default. Override via `--project=mobile-portrait` etc.
  // Names use the short `chromium-*` prefix to match the existing
  // smoke spec convention.
  // Viewport-only specs are filtered by title tag, never skipped in-test (a
  // skip still reports as "skipped"). Tags in a describe or test title:
  //   @desktop-only  runs on chromium-desktop only
  //   @mobile-only   runs on the two mobile projects only
  //   @portrait-only runs on mobile-portrait only
  //   @no-portrait   runs on chromium-desktop and mobile-landscape
  //   @wide-only     runs on chromium-desktop only (needs a wide viewport)
  //   @no-mobile     runs on chromium-desktop only (not meaningful on touch)
  //   @gt800         runs where the viewport is wider than 800px (desktop)
  //   @le800         runs where the viewport is 800px or narrower (mobile)
  projects: [
    {
      name: 'chromium-desktop',
      use: { viewport: { width: 1400, height: 900 }, browserName: 'chromium' },
      grepInvert: /@mobile-only|@portrait-only|@le800/,
    },
    {
      name: 'mobile-portrait',
      use: { viewport: { width: 360,  height: 800 }, browserName: 'chromium', isMobile: true, hasTouch: true },
      grepInvert: /@desktop-only|@no-portrait|@wide-only|@no-mobile|@gt800/,
    },
    {
      name: 'mobile-landscape',
      use: { viewport: { width: 800,  height: 360 }, browserName: 'chromium', isMobile: true, hasTouch: true },
      grepInvert: /@desktop-only|@portrait-only|@wide-only|@no-mobile|@gt800/,
    },
  ],

  // Skip the local dev server when running against an external URL
  // (e.g. PLAYWRIGHT_BASE_URL=https://dev.ramboq.com for cloud diagnostics).
  webServer: process.env.PLAYWRIGHT_SKIP_WEBSERVER || process.env.PLAYWRIGHT_BASE_URL
    ? undefined
    : {
        command: 'npm run dev -- --port 5174 --strictPort',
        url: 'http://localhost:5174',
        reuseExistingServer: !process.env.CI,
        timeout: 60_000,
      },
});
