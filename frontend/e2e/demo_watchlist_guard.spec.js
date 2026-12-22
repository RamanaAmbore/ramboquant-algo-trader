/**
 * Demo / anonymous watchlist guard — MarketPulse mutation controls (mocked).
 *
 * Anonymous (demo) visitors must not see or trigger watchlist mutation
 * controls; authenticated admins must. The demo branch (paper-status
 * branch=main) and the books are mocked so the spec runs on the gate.
 */

import { test, expect } from '@playwright/test';
import { loginAsAdmin } from './fixtures/auth.js';
import { mockPulseEnv, PULSE_BOOK } from './fixtures/pulseEnv.js';
import { mockWatchlistApi, PINNED_LIST } from './fixtures/watchlistMock.js';

const TIMEOUT = 20_000;
const PULSE_PATH = '/pulse';

/** Demo branch + masked book: the anonymous main-site view of /pulse. */
async function mockDemoPulse(page) {
  await mockPulseEnv(page, { rows: PULSE_BOOK.map((r) => ({ ...r, account: 'ZG####' })) });
  // The global Pinned list (read-only for demo) carries one row to render.
  await mockWatchlistApi(page, { lists: [{ ...PINNED_LIST, items: [{ tradingsymbol: 'RELIANCE', exchange: 'NSE' }] }] });
  // Movers: winners and losers on both sides of zero.
  const mover = (sym, i, pct) => ({ tradingsymbol: sym, exchange: 'NSE', last_price: 1000 + i * 50,
    previous_close: 900 + i * 50, change_pct: pct, peak_pct: pct + 0.5, sticky: false });
  const movers = [
    mover('RELIANCE', 0, 3.2), mover('TCS', 1, 2.9), mover('HDFCBANK', 2, 2.5),
    mover('INFY', 3, -2.1), mover('ITC', 4, -2.6), mover('SBIN', 5, -3.0),
  ];
  // Daily closes for the pinned grid's sparkline cells, one series per requested symbol.
  await page.route(/\/api\/quotes\/sparkline/, (route) => {
    let symbols = [];
    try { symbols = JSON.parse(route.request().postData() || '{}').symbols || []; } catch { /* ignore */ }
    const data = {};
    for (const s of symbols) {
      data[s.tradingsymbol] = Array.from({ length: 5 }, (_, i) => 1000 + i * 7 + (s.tradingsymbol.length % 3));
    }
    return route.fulfill({ status: 200, contentType: 'application/json',
      body: JSON.stringify({ data, refreshed_at: new Date().toISOString() }) });
  });
  await page.route('**/api/watchlist/movers', (route) => route.fulfill({
    status: 200, contentType: 'application/json',
    body: JSON.stringify({ movers, threshold_pct: 1.5, session_date: new Date().toISOString().slice(0, 10), captured_at: null }),
  }));
  await page.route(/\/api\/charts\/paper-status/, (r) =>
    r.fulfill({ status: 200, contentType: 'application/json',
      body: JSON.stringify({ branch: 'main', enabled: false, open_order_count: 0 }) }));
}

/** Clear cookies + storage, then open /pulse anonymously. */
async function visitPulseAnon(page) {
  await page.context().clearCookies();
  await page.evaluate(() => {
    try { localStorage.clear(); } catch {}
    try { sessionStorage.clear(); } catch {}
  }).catch(() => {});
  await mockDemoPulse(page);
  await page.goto(PULSE_PATH, { waitUntil: 'domcontentloaded', timeout: TIMEOUT });
  // Grids paint from the mocked book; wait for one row before asserting absence.
  await expect(page.locator('.ag-row').first()).toBeAttached({ timeout: TIMEOUT });
}

// ── Anon / demo path ──────────────────────────────────────────────────────────

test.describe('MarketPulse watchlist guard — anonymous demo visitor', () => {
  test('manage watchlist button (mp-add-btn) is NOT present for anon user', async ({ page }) => {
    await visitPulseAnon(page);
    await expect(page.locator('.mp-add-btn')).toHaveCount(0);
  });

  test("pressing '/' does NOT open the manage popup for anon user", async ({ page }) => {
    await visitPulseAnon(page);
    await page.keyboard.press('/');
    await expect(page.locator('.search-modal')).toHaveCount(0);
  });

  test('per-row × remove buttons (sym-remove) are absent for anon user', async ({ page }) => {
    await visitPulseAnon(page);
    await expect(page.locator('.sym-remove')).toHaveCount(0);
  });

  test('per-row reorder buttons (sym-move) are absent for anon user', async ({ page }) => {
    await visitPulseAnon(page);
    await expect(page.locator('.sym-move')).toHaveCount(0);
  });

  test('pinned watchlist renders at least 1 row for anon user', async ({ page }) => {
    await visitPulseAnon(page);
    const pinnedRows = page.locator('.mp-bucket-pinwatch .ag-center-cols-container .ag-row');
    await expect(pinnedRows.first()).toBeAttached({ timeout: TIMEOUT });
    expect(await pinnedRows.count()).toBeGreaterThanOrEqual(1);
  });

  test('Winners tab renders rows for anon user', async ({ page }) => {
    await visitPulseAnon(page);
    await expect(page.locator('.mp-bucket-winners').first()).toBeVisible({ timeout: TIMEOUT });
    const winnersRows = page.locator('.mp-bucket-winners .ag-center-cols-container .ag-row');
    await expect(winnersRows.first()).toBeAttached({ timeout: TIMEOUT });
    expect(await winnersRows.count()).toBeGreaterThanOrEqual(1);
  });

  test('Losers tab renders rows for anon user', async ({ page }) => {
    await visitPulseAnon(page);
    await expect(page.locator('.mp-bucket-losers').first()).toBeVisible({ timeout: TIMEOUT });
    const losersRows = page.locator('.mp-bucket-losers .ag-center-cols-container .ag-row');
    await expect(losersRows.first()).toBeAttached({ timeout: TIMEOUT });
    expect(await losersRows.count()).toBeGreaterThanOrEqual(1);
  });

  test('sparkline SVGs present in pinned grid for anon user', async ({ page }) => {
    await visitPulseAnon(page);
    const sparkSvgs = page.locator('.mp-bucket-pinwatch .spark-cell svg');
    await expect(sparkSvgs.first()).toBeAttached({ timeout: TIMEOUT });
    expect(await sparkSvgs.count()).toBeGreaterThan(0);
  });

  test('right-click context menu has no watchlist mutation items for anon user', async ({ page }) => {
    await visitPulseAnon(page);
    const rows = page.locator('.mp-bucket-pinwatch .ag-center-cols-container .ag-row');
    await expect(rows.first()).toBeAttached({ timeout: TIMEOUT });
    await rows.first().click({ button: 'right' });

    // ag-Grid menus render as role="menu" / .ag-menu when they open; wait briefly for one.
    await page.locator('[role="menu"], .ag-menu').first().waitFor({ state: 'attached', timeout: 1_500 }).catch(() => {});
    const menuItems = page.locator('[role="menuitem"], .ag-menu-option');
    const menuText = (await menuItems.allTextContents()).join(' | ').toLowerCase();
    expect(menuText).not.toContain('add to watchlist');
    expect(menuText).not.toContain('remove from watchlist');
    await page.keyboard.press('Escape');
  });
});

// ── Authenticated admin path ──────────────────────────────────────────────────

test.describe('MarketPulse watchlist guard — authenticated admin', () => {
  test.beforeEach(async ({ page }) => {
    await loginAsAdmin(page);
    await mockPulseEnv(page);
  });

  test('manage watchlist button IS present for authenticated admin', async ({ page }) => {
    await page.goto(PULSE_PATH, { waitUntil: 'domcontentloaded', timeout: TIMEOUT });
    await expect(page.locator('.mp-add-btn')).toBeVisible({ timeout: TIMEOUT });
  });

  test('clicking manage button opens the manage popup for authenticated admin', async ({ page }) => {
    await page.goto(PULSE_PATH, { waitUntil: 'domcontentloaded', timeout: TIMEOUT });
    const btn = page.locator('.mp-add-btn');
    await expect(btn).toBeVisible({ timeout: TIMEOUT });
    await btn.click();
    // ModalShell owns the overlay; the Manage-watchlists panel is .search-modal.
    await expect(page.locator('.search-modal').first()).toBeVisible({ timeout: TIMEOUT });
    await page.keyboard.press('Escape');
  });

  test('at least one per-row × remove button exists in pinned/watchlist grids for admin', async ({ page }) => {
    // A user-owned (non-global) list with one item: the renderer hides × on global rows.
    const json = (body) => ({ status: 200, contentType: 'application/json', body: JSON.stringify(body) });
    const now = '2026-12-15T10:00:00+00:00';
    await page.route(/\/api\/watchlist\/?$/, (route) => route.fulfill(json([
      { id: 9001, name: 'E2E list', sort_order: 0, is_default: true, is_pinned: false, item_count: 1, created_at: now, updated_at: now, is_global: false },
    ])));
    await page.route(/\/api\/watchlist\/9001$/, (route) => route.fulfill(json({
      id: 9001, name: 'E2E list', sort_order: 0, is_default: true, is_pinned: false, created_at: now, updated_at: now,
      items: [{ id: 5001, watchlist_id: 9001, tradingsymbol: 'RELIANCE', exchange: 'NSE', sort_order: 0, added_at: now, alias: null }],
    })));
    await page.route(/\/api\/watchlist\/9001\/quotes$/, (route) => route.fulfill(json({
      watchlist_id: 9001, refreshed_at: now,
      items: [{ item_id: 5001, tradingsymbol: 'RELIANCE', quote_symbol: 'RELIANCE', exchange: 'NSE', ltp: 2950, bid: null, ask: null, open: 2900, high: 2960, low: 2890, close: 2930, change: 20, change_pct: 0.69 }],
    })));
    await page.goto(PULSE_PATH, { waitUntil: 'domcontentloaded', timeout: TIMEOUT });
    await expect(page.locator('.sym-remove').first()).toBeAttached({ timeout: TIMEOUT });
    expect(await page.locator('.sym-remove').count()).toBeGreaterThan(0);
  });
});
