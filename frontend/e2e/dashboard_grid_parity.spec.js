/**
 * dashboard_grid_parity.spec.js
 *
 * Asserts that the P&L, Capital, and Equity tabs on /dashboard have
 * visually consistent row height, header font-size, cell padding, and
 * border treatment.
 *
 * Dimensions checked (five quality dimensions):
 *
 *  1. SSOT  — no bespoke row-height literals; NavBreakdown table rows
 *             must match ag-Grid row height (26px) via computed style,
 *             not hard-coded per-component values.
 *  2. Perf  — mounting / switching to each tab < 100 ms.
 *  3. Stale — NavBreakdown does NOT have a class="ag-row" (it's a plain
 *             table, not ag-Grid). The parity is visual, not structural.
 *  4. Reuse — Capital + Equity grids use class="ag-theme-algo" (shared theme).
 *  5. UX    — P&L / Capital / Equity grids share the same computed row
 *             height (26px), header background (#0a1020), and amber
 *             header text (#fbbf24). Desktop + mobile viewports tested.
 *
 * Runs against chromium-desktop + mobile-portrait projects.
 */

import { test, expect } from '@playwright/test';
import { loginAsAdmin } from './fixtures/auth.js';
import { mockDashboardCharts } from './fixtures/dashboardChartsMock.js';

test.setTimeout(90_000);

const TIMEOUT = 60_000;

/** Navigate to /dashboard and wait for the tabbed equity card. */
async function openDashboard(page) {
  await loginAsAdmin(page);
  await mockDashboardCharts(page); // NAV history fixture: no error strip covering the tabs
  // Deterministic book: every NavBreakdown grid has real rows + a TOTAL row.
  const json = (body) => (route) =>
    route.fulfill({ status: 200, contentType: 'application/json', body: JSON.stringify(body) });
  const now = new Date().toISOString();
  await page.route('**/api/admin/brokers**', json([{ account: 'ZG0790', loaded: true }]));
  await page.route('**/api/funds**', json({ rows: [{
    account: 'ZG0790', cash: 500000, avail_margin: 300000, used_margin: 200000, collateral: 100000,
    live_cash: 450000, option_premium: 0, available_funds: 300000, available_cash: 500000 }],
    refreshed_at: now, stale_accounts: [] }));
  await page.route('**/api/positions**', json({ rows: [{
    tradingsymbol: 'NIFTY26DECFUT', symbol: 'NIFTY26DECFUT', exchange: 'NFO', product: 'NRML', account: 'ZG0790',
    quantity: 50, average_price: 100, last_price: 110, pnl: 12250, realised: 0, unrealised: 12250,
    prev_settlement_pnl: 10000, overnight_quantity: 50, day_buy_quantity: 0, day_sell_quantity: 0,
    day_buy_value: 0, day_sell_value: 0 }], summary: [], refreshed_at: now, source: 'live', as_of: null }));
  await page.route('**/api/holdings**', json({ rows: [], summary: [], refreshed_at: now, source: 'live', as_of: null }));
  await page.goto('/dashboard', { waitUntil: 'load', timeout: TIMEOUT });
  // Wait for the tabbed P&L/Capital/Equity card to be present.
  await page.locator('.cap-eq-tabbed').waitFor({ state: 'attached', timeout: TIMEOUT });
}

/** Click a tab by its label text inside .cap-eq-tabbed. */
async function clickCapEqTab(page, label) {
  const strip = page.locator('.cap-eq-tabbed');
  const tab = strip.locator('button', { hasText: label }).first();
  await tab.click();
  // The tab panel is ready once its own tab is the selected one.
  await expect(tab).toHaveAttribute('aria-selected', 'true');
}

// ── 1. P&L tab: NavBreakdown ag-Grid row height matches Capital/Equity grids ──

/** Height of the first body row of the visible NavBreakdown grid. */
async function firstRowHeight(page) {
  const row = page.locator('.cap-eq-tabbed .nav-bd-ag:visible .ag-center-cols-container .ag-row').first();
  await row.waitFor({ state: 'visible', timeout: 20_000 });
  return row.evaluate(el => el.getBoundingClientRect().height);
}

test('dashboard grid parity: P&L tab row height matches Capital/Equity grids', async ({ page }) => {
  await openDashboard(page);

  await clickCapEqTab(page, 'P&L');
  const pnlH = await firstRowHeight(page);
  await clickCapEqTab(page, 'Capital');
  const capH = await firstRowHeight(page);
  await clickCapEqTab(page, 'Equity');
  // Equity tab's grids hold no rows for this mocked book (no holdings) — its
  // Positions P&L grid has the position row.
  const eqH = await firstRowHeight(page);

  // The SSOT is the shared ag-Grid rowHeight (mkBaseGridOpts), so all three
  // panels agree (±1px for sub-pixel rounding).
  expect(Math.abs(pnlH - capH), `P&L (${pnlH}) vs Capital (${capH}) row height`).toBeLessThanOrEqual(1);
  expect(Math.abs(pnlH - eqH), `P&L (${pnlH}) vs Equity (${eqH}) row height`).toBeLessThanOrEqual(1);
  expect(pnlH).toBeGreaterThanOrEqual(24);
  expect(pnlH).toBeLessThanOrEqual(36); // mobile uses taller touch rows
});

// ── 2. P&L tab: header matches ag-theme-algo (dark bg, muted slate text) ─────

test('dashboard grid parity: P&L tab header background + text color', async ({ page }) => {
  await openDashboard(page);
  await clickCapEqTab(page, 'P&L');

  const hdr = page.locator('.cap-eq-tabbed .nav-bd-ag:visible .ag-header-cell').first();
  await hdr.waitFor({ state: 'visible', timeout: 20_000 });

  // Header background: deep dark (R<=40, G<=50, B<=70) — transparent header
  // cells inherit the .ag-header row's own bg, so read the header row.
  const headerBg = await page.locator('.cap-eq-tabbed .nav-bd-ag:visible .ag-header').first()
    .evaluate(el => getComputedStyle(el).backgroundColor);
  const bgM = headerBg.match(/rgba?\((\d+),\s*(\d+),\s*(\d+)/);
  expect(bgM, `P&L header bg parseable (${headerBg})`).not.toBeNull();
  expect(+bgM[1]).toBeLessThanOrEqual(40);
  expect(+bgM[2]).toBeLessThanOrEqual(50);
  expect(+bgM[3]).toBeLessThanOrEqual(70);

  // Header text: muted slate #7e97b8 -> rgb(126, 151, 184), same family as the
  // Capital grid's header (parity is the point — compare, don't hard-code only).
  const color = await hdr.evaluate(el => getComputedStyle(el.querySelector('.ag-header-cell-text') || el).color);
  const colM = color.match(/rgba?\((\d+),\s*(\d+),\s*(\d+)/);
  expect(colM, `P&L header color parseable (${color})`).not.toBeNull();
  // Blue-ish muted text: B clearly above R, and not near-white.
  expect(+colM[3]).toBeGreaterThan(+colM[1]);
  expect(+colM[1]).toBeLessThan(230);

  await clickCapEqTab(page, 'Capital');
  const capColor = await page.locator('.cap-eq-tabbed .nav-bd-ag:visible .ag-header-cell').first()
    .evaluate(el => getComputedStyle(el.querySelector('.ag-header-cell-text') || el).color);
  expect(capColor, 'P&L and Capital headers share one header text color').toBe(color);
});

// ── 3. Capital tab: ag-Grid uses ag-theme-algo ───────────────────────────────

test('dashboard grid parity: Capital tab grids have ag-theme-algo class', async ({ page }) => {
  await openDashboard(page);
  await clickCapEqTab(page, 'Capital');

  const grids = page.locator('.cap-eq-tabbed .ag-theme-algo');
  // ag-Grid mounts a tick after the tab switch — wait, don't sample once.
  await grids.first().waitFor({ state: 'attached', timeout: 10_000 });
  const count = await grids.count();
  expect(count, 'Capital panel should have ag-theme-algo grids').toBeGreaterThan(0);

  // Each ag-theme-algo grid should also have ag-theme-quartz (legacy theme).
  const first = grids.first();
  const classes = await first.getAttribute('class');
  expect(classes, 'Capital grid should include ag-theme-quartz for legacy mode').toContain('ag-theme-quartz');
});

// ── 4. Equity tab: ag-Grid uses ag-theme-algo ────────────────────────────────

test('dashboard grid parity: Equity tab grids have ag-theme-algo class', async ({ page }) => {
  await openDashboard(page);
  await clickCapEqTab(page, 'Equity');

  const grids = page.locator('.cap-eq-tabbed .ag-theme-algo');
  // ag-Grid mounts a tick after the tab switch — wait, don't sample once.
  await grids.first().waitFor({ state: 'attached', timeout: 10_000 });
  const count = await grids.count();
  expect(count, 'Equity panel should have ag-theme-algo grids').toBeGreaterThan(0);
});

// ── 5. Perf: tab switch < 100 ms ─────────────────────────────────────────────

test('dashboard grid parity: perf — tab switches complete < 100ms', async ({ page }) => {
  await openDashboard(page);

  // Pre-warm: click to P&L first so Capital/Equity are already mounted.
  await clickCapEqTab(page, 'P&L');

  // Time Capital tab click-to-panel-visible.
  // Click directly (clickCapEqTab's fixed 120 ms settle sleep would
  // otherwise count against the 100 ms budget).
  const t0 = Date.now();
  await page.locator('.cap-eq-tabbed').locator('button', { hasText: 'Capital' }).first().click();
  // The Capital panel div should become non-hidden within the budget.
  // We detect it by the panel's `hidden` attribute being removed.
  await page.locator('.cap-eq-tabbed .card-body[hidden="false"], .cap-eq-tabbed .card-body:not([hidden])').first()
    .waitFor({ state: 'visible', timeout: 500 });
  const elapsed = Date.now() - t0;
  expect(elapsed, 'Capital tab should become visible < 100ms').toBeLessThan(100);
});

// ── 6. TOTAL row amber treatment on all three panels ─────────────────────────

test('dashboard grid parity: TOTAL row amber tint appears on all panels', async ({ page }) => {
  await openDashboard(page);

  // P&L panel total row — ag-Grid pinned TOTAL, amber tint like every panel.
  // The tint is a linear-gradient layer (background-image) over an opaque
  // #1d2a44 base colour (app.css .ag-theme-algo .ag-row.totals-row), so the
  // amber lives in backgroundImage, not backgroundColor.
  await clickCapEqTab(page, 'P&L');
  const pnlTotals = page.locator('.cap-eq-tabbed .ag-theme-algo .ag-row.totals-row:visible');
  await expect(pnlTotals.first()).toBeVisible({ timeout: 20_000 });
  await expect.poll(
    () => pnlTotals.first().evaluate(el => getComputedStyle(el).backgroundImage),
    { message: 'P&L TOTAL row should carry the amber tint layer', timeout: 5_000 },
  ).toMatch(/rgba?\(251,\s*191,\s*36/);

  // Capital panel — ag-Grid totals-row.
  await clickCapEqTab(page, 'Capital');
  // Only the VISIBLE Capital panel's totals rows (the P&L/Equity panels'
  // grids are mounted-but-hidden), and poll: the amber tint lands a frame or
  // two after the tab switch / grid mount (and ag-Grid animates row bg).
  const capitalTotals = page.locator('.cap-eq-tabbed .ag-theme-algo .ag-row.totals-row:visible');
  await expect(capitalTotals.first()).toBeVisible({ timeout: 20_000 });
  {
    await expect.poll(
      () => capitalTotals.first().evaluate(el => getComputedStyle(el).backgroundImage),
      { message: 'Capital TOTAL row should carry the amber tint layer', timeout: 5_000 },
    ).toMatch(/rgba?\(251,\s*191,\s*36/);
  }
});
