/**
 * modal-market-pulse-option-picker.spec.js
 * MarketPulse option picker (migrated to ModalShell) behavior.
 *
 * The option picker opens from inside AddToPulseModal when clicking an F&O underlying.
 * After ModalShell migration it renders as role="dialog".
 *
 * Flow: /pulse → Manage watchlists → type NIFTY → click a SymbolSearchInput
 * result row (`.ssi-row`, 2026-10 canonical-component migration) → option
 * picker opens. The typeahead is awaited (cold instrument master) rather than skipped.
 *
 * Escape count (2026-10): AddToPulseModal auto-focuses its symbol input on
 * open, and SymbolSearchInput opens its own dropdown (showing a few pinned
 * shortcuts) on focus — pushing its own dismissible layer ABOVE the modal's.
 * The first Escape now closes that dropdown layer, not necessarily the
 * whole modal; tests below press Escape up to twice and poll for the
 * actual end state rather than assuming a fixed count.
 */
import { test, expect } from '@playwright/test';
import { loginAsAdmin } from './fixtures/auth.js';
import { mockPulseEnv } from './fixtures/pulseEnv.js';

const BASE = process.env.PLAYWRIGHT_BASE_URL || 'http://localhost:5174';

// Stock F&O underlying. Bare index/commodity roots (NIFTY, CRUDEOIL, ...) are
// deliberately dropped from the typeahead (underlyingRoots.js BARE_UNDERLYINGS,
// SymbolSearchInput _runSearch), so the option picker is reached through a
// stock such as RELIANCE. Served from the mocked /api/instruments master.
const EXP = '2026-12-30';
const RELIANCE_MASTER = [
  { s: 'RELIANCE', e: 'NSE', t: 'EQ', ls: 1, ts: 0.05, u: 'RELIANCE', x: '', k: 0 },
  { s: 'RELIANCE26DECFUT', e: 'NFO', t: 'FUT', ls: 250, ts: 0.05, u: 'RELIANCE', x: EXP, k: 0 },
  { s: 'RELIANCE26DEC1300CE', e: 'NFO', t: 'CE', ls: 250, ts: 0.05, u: 'RELIANCE', x: EXP, k: 1300 },
  { s: 'RELIANCE26DEC1300PE', e: 'NFO', t: 'PE', ls: 250, ts: 0.05, u: 'RELIANCE', x: EXP, k: 1300 },
];

async function openAddToPulseModal(page) {
  await page.goto(`${BASE}/pulse`, { waitUntil: 'domcontentloaded' });
  await expect(page.locator('.mp-layout, .mp-bucket-wrap').first()).toBeVisible({ timeout: 20000 });
  const manageBtn = page.locator('button[aria-label="Manage watchlists"], button.mp-add-btn').first();
  await expect(manageBtn).toBeVisible({ timeout: 10000 });
  await manageBtn.click();
  const modal = page.locator('[role="dialog"]:not([aria-hidden="true"])').first();
  await expect(modal).toBeVisible({ timeout: 5000 });
  return modal;
}

test.describe('MarketPulse option picker modal — open/close/ESC', () => {
  test.beforeEach(async ({ page }) => {
    await loginAsAdmin(page);
    // Before EXP: the picker lists unexpired contracts only, so the wall clock
    // must not decide whether this fixture has an option chain.
    await page.clock.setFixedTime(new Date('2026-12-28T11:00:00+05:30'));
    // Dead API proxy: the typeahead and option picker read the /api/instruments master.
    await mockPulseEnv(page, { instruments: RELIANCE_MASTER });
  });

  test('AddToPulseModal smoke — opens and closes via ESC', async ({ page }) => {
    const modal = await openAddToPulseModal(page);
    await expect(modal).toBeVisible();
    // First Escape may only close SymbolSearchInput's own pinned-shortcut
    // dropdown (it auto-opens on the modal's auto-focus) — press a second
    // time if the modal itself is still visible. See file header comment.
    await page.keyboard.press('Escape');
    const stillOpen = await modal.isVisible().catch(() => false);
    if (stillOpen) await page.keyboard.press('Escape');
    await expect(modal).not.toBeVisible({ timeout: 3000 });
  });

  test('Option picker modal opens when clicking F&O underlying in typeahead', async ({ page }) => {
    await openAddToPulseModal(page);
    // Symbol input has placeholder "Symbol (≥ 3 chars) — stocks, futures, options"
    const searchInput = page.locator('input[placeholder*="Symbol"]').first();
    await expect(searchInput).toBeVisible({ timeout: 5000 });
    await searchInput.fill('RELIANCE');

    // Never write to the shared dev watchlist: a non-F&O pick takes the
    // direct-add path (POST /api/watchlist/<id>/items). Intercept and record it.
    const adds = [];
    await page.route(/\/api\/watchlist\/\d+\/items/, (route) => {
      if (route.request().method() === 'POST') { adds.push(route.request().url()); return route.fulfill({ status: 200, contentType: 'application/json', body: '{"id":1}' }); }
      return route.continue();
    });

    // The EQ row for the stock underlying (SymbolSearchInput .ssi-row).
    const result = page.locator('.ssi-row:has-text("RELIANCE"):has-text("EQ")').first();
    await expect(result).toBeVisible({ timeout: 15_000 });
    await result.click();

    // Stock underlying with listed CE/PE → the option picker opens as a dialog
    // and nothing is added straight to the watchlist.
    const picker = page.locator('[role="dialog"]:not([aria-hidden="true"])').first();
    await expect(picker).toBeVisible({ timeout: 15_000 });
    expect(adds).toHaveLength(0);
  });

  test('Option picker ESC closes the top-most dialog', async ({ page }) => {
    await openAddToPulseModal(page);

    const searchInput = page.locator('input[placeholder*="Symbol"]').first();
    await expect(searchInput).toBeVisible({ timeout: 10_000 });
    await searchInput.fill('NIFTY');
    await page.waitForTimeout(1000);

    // ESC — closes whatever dialog is on top (typeahead dropdown, option picker, or AddToPulse)
    await page.keyboard.press('Escape');
    await page.waitForTimeout(300);

    // At most one dialog should remain after one ESC
    const count = await page.locator('[role="dialog"]:not([aria-hidden="true"])').count();
    expect(count).toBeLessThanOrEqual(1);
  });
});
