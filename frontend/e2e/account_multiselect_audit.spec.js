// Verifies every position/holdings surface has the account MultiSelect:
//   /pulse           — MarketPulse toolbar
//   /performance     — PerformancePage toolbar
//   /dashboard       — Equity card: no per-card picker (retired 2026-10)
//   /admin/derivatives   — already had it before this sprint
// Book + API data are mocked (dead API proxy in the gate), so every picker
// renders from the same deterministic two-account book.
import { test, expect } from '@playwright/test';
import { loginAsAdmin } from './fixtures/auth.js';
import { mockPulseEnv } from './fixtures/pulseEnv.js';
import { mockDerivativesApi } from './fixtures/derivMock.js';

test('every positions/holdings surface has account MultiSelect', async ({ page }) => {
  await page.setViewportSize({ width: 1440, height: 900 });
  await mockPulseEnv(page);
  await mockDerivativesApi(page);
  await loginAsAdmin(page);

  // /dashboard — the per-card account picker was retired in the 2026-10
  // CardHeader adoption sweep (the account scope lives in NavStrip/NavBreakdown).
  // Wait for the dashboard shell to render, then assert no account picker is
  // mounted anywhere on the page.
  await page.goto('/dashboard', { waitUntil: 'domcontentloaded' });
  await expect(page.getByText('Dashboard', { exact: false }).first()).toBeVisible({ timeout: 20_000 });
  await expect(page.locator('.rbq-multi-trigger[aria-label*="by broker account"]')).toHaveCount(0);

  // /pulse — one picker per bucket header (Positions / Holdings)
  await page.goto('/pulse', { waitUntil: 'domcontentloaded' });
  const pulseAcct = page.locator('.mp-head-acct-ms .rbq-multi-trigger[aria-label="Filter Positions by broker account"]');
  await expect(pulseAcct).toBeVisible({ timeout: 20_000 });
  console.log('[/pulse] MultiSelect placeholder:', await pulseAcct.textContent());

  // /performance — PerformancePage toolbar
  await page.goto('/performance', { waitUntil: 'domcontentloaded' });
  const perfAcct = page.locator('.acct-multi .rbq-multi-trigger').first();
  await expect(perfAcct).toBeVisible({ timeout: 20_000 });
  console.log('[/performance] MultiSelect placeholder:', await perfAcct.textContent());

  // /admin/derivatives — already had it
  await page.goto('/admin/derivatives', { waitUntil: 'domcontentloaded' });
  const optsAcct = page.locator('.rbq-multi-trigger').first();
  await expect(optsAcct).toBeVisible({ timeout: 20_000 });
});
