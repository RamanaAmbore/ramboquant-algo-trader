// Verifies every position/holdings surface has the account MultiSelect:
//   /pulse           — MarketPulse toolbar
//   /performance     — PerformancePage toolbar
//   /dashboard       — Equity card: no per-card picker (retired 2026-10)
//   /admin/derivatives   — already had it before this sprint
import { test, expect } from '@playwright/test';
import { loginAsAdmin } from './fixtures/auth.js';

test('every positions/holdings surface has account MultiSelect', async ({ page }) => {
  await page.setViewportSize({ width: 1440, height: 900 });
  await loginAsAdmin(page);

  // /dashboard Equity card — the per-card account picker was retired in the
  // 2026-10 CardHeader adoption sweep (the card is a firm-wide summary; the
  // account scope lives in NavStrip/NavBreakdown). Guard it stays gone so a
  // stray second account-filter state does not creep back in.
  await page.goto('/dashboard', { waitUntil: 'domcontentloaded' });
  await page.waitForTimeout(2500);
  await expect(page.locator('.bucket-eq .rbq-multi-trigger')).toHaveCount(0);

  // /pulse — one picker per bucket header (Positions / Holdings)
  await page.goto('/pulse', { waitUntil: 'domcontentloaded' });
  await page.waitForTimeout(2000);
  const pulseAcct = page.locator('.mp-head-acct-ms .rbq-multi-trigger[aria-label="Filter Positions by broker account"]');
  await expect(pulseAcct).toBeVisible({ timeout: 20_000 });
  console.log('[/pulse] MultiSelect placeholder:', await pulseAcct.textContent());

  // /performance — PerformancePage toolbar
  await page.goto('/performance', { waitUntil: 'domcontentloaded' });
  await page.waitForTimeout(2000);
  const perfAcct = page.locator('.acct-multi .rbq-multi-trigger').first();
  await expect(perfAcct).toBeVisible({ timeout: 20_000 });
  console.log('[/performance] MultiSelect placeholder:', await perfAcct.textContent());

  // /admin/derivatives — already had it
  await page.goto('/admin/derivatives', { waitUntil: 'domcontentloaded' });
  await page.waitForTimeout(1500);
  const optsAcct = page.locator('.rbq-multi-trigger').first();
  await expect(optsAcct).toBeVisible({ timeout: 20_000 });
});
