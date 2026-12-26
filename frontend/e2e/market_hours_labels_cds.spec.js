/**
 * #103 (CFG-24): hour hints come from the shared market-hours data. The
 * market badge popup states the CDS window from /api/market/status `sessions`
 * (CDS 09:00-17:00, distinct from the MCX/NSE windows), and the public Market
 * page quotes one consistent content-refresh window. All APIs mocked.
 */
import { test, expect } from '@playwright/test';
import { loginAsAdmin } from './fixtures/auth.js';

const BASE = process.env.PLAYWRIGHT_BASE_URL || 'http://localhost:5174';

test('market badge popup renders the CDS window from server sessions', async ({ page }) => {
  await page.route('**/api/market/status', (route) => route.fulfill({
    status: 200, contentType: 'application/json',
    body: JSON.stringify({
      nse_open: true, mcx_open: true, any_open: true, is_holiday: false, cds_open: true,
      checked_at: new Date().toISOString(),
      sessions: {
        nse: { open: '09:15', close: '15:30', special: false },
        mcx: { open: '09:00', close: '23:30', special: false },
        cds: { open: '09:00', close: '17:00', special: false },
      },
    }),
  }));
  await page.goto(`${BASE}/signin`, { waitUntil: 'domcontentloaded' });
  await loginAsAdmin(page);
  await page.goto(`${BASE}/dashboard`, { waitUntil: 'domcontentloaded' });
  const pill = page.locator('[data-testid="algo-ts-market-badge-any"]').first();
  await expect(pill).toBeVisible({ timeout: 15_000 });
  await pill.click();
  const body = page.locator('body');
  await expect(body).toContainText('CDS 09:00-17:00 IST', { timeout: 10_000 });
  await expect(body).toContainText('NSE 09:15-15:30 IST');
  await expect(body).toContainText('MCX 09:00-23:30 IST');
});

test('public market page quotes one refresh window, not two', async ({ page }) => {
  await page.route('**/api/market**', (route) => {
    if (!route.request().url().includes('/api/market')) return route.fallback();
    return route.fulfill({ status: 200, contentType: 'application/json',
      body: JSON.stringify({ content: 'Market report is temporarily unavailable.' }) });
  });
  await page.goto(`${BASE}/market`, { waitUntil: 'domcontentloaded' });
  const sub = page.locator('.market-empty-sub').first();
  await expect(sub).toBeVisible({ timeout: 15_000 });
  await expect(sub).toContainText('05:30-08:00 IST');
  await expect(page.locator('body')).not.toContainText('08:30 IST');
});
