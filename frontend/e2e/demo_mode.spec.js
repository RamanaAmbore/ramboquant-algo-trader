/**
 * Demo mode — anonymous-on-main flow (mocked).
 *
 * Demo mode is `!$authStore.user && paperStatus.branch === 'main'` in the
 * (algo) layout. The branch signal and the masked book are mocked so the
 * spec runs on the gate and does not depend on which branch the server runs.
 * The server-side write-attempt contract (401 on writes) needs the real API,
 * so it lives in demo_mode.live.spec.js.
 */

import { test, expect } from '@playwright/test';
import { visitAnonymous } from './fixtures/auth.js';

const TIMEOUT = 20_000;
const NOW = () => new Date().toISOString();

/** Demo-branch paper status and a masked book, as the anonymous main site serves them. */
async function mockDemoEnv(page) {
  await page.route(/\/api\/charts\/paper-status/, (r) =>
    r.fulfill({ status: 200, contentType: 'application/json',
      body: JSON.stringify({ branch: 'main', enabled: false, open_order_count: 0 }) }));
  await page.route(/\/api\/positions/, (r) =>
    r.fulfill({ status: 200, contentType: 'application/json', body: JSON.stringify({
      rows: [{ tradingsymbol: 'NIFTY26DECFUT', symbol: 'NIFTY26DECFUT', exchange: 'NFO', product: 'NRML',
        account: 'ZG####', quantity: 50, average_price: 100, last_price: 110, pnl: 500, realised: 0,
        unrealised: 500, prev_settlement_pnl: 0, overnight_quantity: 50, day_buy_quantity: 0,
        day_sell_quantity: 0, day_buy_value: 0, day_sell_value: 0 }],
      summary: [], refreshed_at: NOW(), source: 'live', as_of: null }) }));
  await page.route(/\/api\/holdings/, (r) =>
    r.fulfill({ status: 200, contentType: 'application/json',
      body: JSON.stringify({ rows: [], summary: [], refreshed_at: NOW(), source: 'live', as_of: null }) }));
  await page.route(/\/api\/funds/, (r) =>
    r.fulfill({ status: 200, contentType: 'application/json',
      body: JSON.stringify({ rows: [], refreshed_at: NOW(), stale_accounts: [] }) }));
}

test.describe('Demo mode — anonymous-on-main', () => {
  test.beforeEach(async ({ page }) => {
    await visitAnonymous(page);
    await mockDemoEnv(page);
  });

  test('anonymous /dashboard is NOT redirected to /signin', async ({ page }) => {
    await page.goto('/dashboard', { waitUntil: 'domcontentloaded' });
    await page.waitForURL(/\/dashboard/, { timeout: TIMEOUT });
    expect(page.url()).not.toContain('/signin');
  });

  test('demo banner states demo mode, paper-only, and the navbar offers Sign In', async ({ page }) => {
    await page.goto('/dashboard', { waitUntil: 'domcontentloaded' });
    const banner = page.locator('.demo-banner').first();
    await expect(banner).toBeVisible({ timeout: TIMEOUT });
    await expect(banner).toContainText(/demo mode/i);
    await expect(banner).toContainText(/paper trades only/i);
    await expect(banner).toContainText(/no real orders/i);
    // The sign-in affordance is the navbar button, not the banner copy.
    await expect(page.getByRole('button', { name: 'Sign In' }).first()).toBeVisible({ timeout: TIMEOUT });
  });

  test('navbar shows DEMO badge', async ({ page }) => {
    await page.goto('/dashboard', { waitUntil: 'domcontentloaded' });
    // Desktop and mobile headers each render a DEMO badge; the one for this viewport is visible.
    const demoBadge = page.locator('.algo-mode-demo:visible').first();
    await expect(demoBadge).toBeVisible({ timeout: TIMEOUT });
  });

  test('admin-only nav links hidden in demo (Settings/Brokers/Users)', async ({ page }) => {
    await page.goto('/dashboard', { waitUntil: 'domcontentloaded' });
    await expect(page.locator('.demo-banner').first()).toBeVisible({ timeout: TIMEOUT });
    // The adminOnly filter drops the link entirely, so the anchor is absent from the DOM.
    await expect(page.locator('a[href="/admin/settings"]')).toHaveCount(0);
    await expect(page.locator('a[href="/admin/brokers"]')).toHaveCount(0);
    await expect(page.locator('a[href="/admin"][href$="/admin"]')).toHaveCount(0);
  });

  test('account values rendered masked ZG####, never a raw account id', async ({ page }) => {
    await page.goto('/dashboard', { waitUntil: 'domcontentloaded' });
    const masked = page.locator('.ag-col-acct', { hasText: /ZG#{4,}/ }).first();
    await expect(masked, 'a masked account cell renders').toBeVisible({ timeout: TIMEOUT });
    const acctTexts = await page.locator('.ag-col-acct').allInnerTexts();
    const real = acctTexts.find((t) => /Z[A-Z]\d{4,}/.test(t));
    expect(real, `expected no unmasked Z[A-Z]\\d{4,} cell — got ${acctTexts.join(', ')}`).toBeUndefined();
  });
});
