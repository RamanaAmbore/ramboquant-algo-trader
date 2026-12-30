/**
 * pnl_sync.spec.js
 *
 * P&L value surfaces, rendered in a real browser against MOCKED APIs
 * (page.route on /api/positions, /api/market/status). Nothing here reads
 * live broker data, so every expected figure is derived from the fixture.
 *
 * Current contract (frontend/src/lib/data/nav.js):
 *   baseDayPnlForPosition(p) = currentTotalProfit(p) − prev_settlement_pnl
 *     (0 base when no prior-session snapshot exists), with a baseline-gap
 *     row falling back to baselineGapDayPnlSubstitute(p) = pnl.
 *   currentTotalProfit(p) = realised + unrealised, falling back to `pnl`
 *     only when both legs are exactly 0.
 *
 * Scenarios (rendered):
 *   1. Exited overnight position (qty 0, realised 2000) → NavStrip P Market
 *      slot shows ₹2K, not 0.
 *   2. New intraday position (overnight 0, no realised/unrealised, pnl 2000)
 *      → P Market slot shows ₹2K.
 *   3. Normal open overnight position (unrealised 5000, prev settlement
 *      3000) → P Market slot shows the baseline diff ₹2K.
 *   4. Derivatives Legs grid → the exited leg's EXP P&L cell is 2K (a closed
 *      F&O leg's realised P&L is locked in, not dropped).
 *   5. Derivatives TOTAL row EXP P&L = sum of the per-leg EXP P&L cells.
 *   6. Derivatives payoff stat "Exp P&L" shows the exact leg sum ₹3,488
 *      (1487.5 open + 2000 closed) once the legs are ticked.
 *   7. Static pins: nav.js baseDayPnlForPosition keeps its baseline-diff
 *      formula and the baseline-gap substitute.
 *   8. Static pins: derivatives _legsExpPnlTotal sums the enabled legs'
 *      per-candidate EXP value (one filter + valuer shell).
 */

import { test, expect } from '@playwright/test';
import { loginAsAdmin } from './fixtures/auth.js';
import { expFigures } from './fixtures/payoffPills.js';
import { mockDerivativesApi } from './fixtures/derivMock.js';
import { readFileSync } from 'fs';

const REPO = new URL('../../', import.meta.url).pathname.replace(/\/$/, '');

test.setTimeout(90_000);

const TIMEOUT = 20_000;

/** @param {import('@playwright/test').Page} page */
async function mockMarketOpen(page) {
  await page.route('**/api/market/status', (route) =>
    route.fulfill({
      status: 200,
      contentType: 'application/json',
      body: JSON.stringify({ nse_open: true, mcx_open: false, any_open: true, is_holiday: false }),
    })
  );
}

/**
 * @param {import('@playwright/test').Page} page
 * @param {Array<Record<string, any>>} rows
 */
async function mockPositions(page, rows) {
  await page.route('**/api/positions**', (route) =>
    route.fulfill({
      status: 200,
      contentType: 'application/json',
      body: JSON.stringify({
        rows,
        summary: [],
        refreshed_at: 'pnl-sync-fixture',
        as_of: null,
        stale_accounts: [],
      }),
    })
  );
}

const BASE_OPT = { account: 'ZG0790', exchange: 'NFO', product: 'NRML', average_price: 120, last_price: 0, close_price: 130, prev_close: 130, day_change_percentage: 0 };

/**
 * /api/options/strategy-analytics payload (shape per derivMock.js
 * defaultStrategy) for the two-leg book. The payoff curve is flat at the
 * legs' total expiry value, so the Exp pill reads that total at any spot.
 * @param {number} expTotal
 */
function legsStrategy(expTotal) {
  const spot = 25000;
  const leg = (symbol, strike) => ({
    symbol, qty: 50, strike, opt_type: 'CE',
    greeks: { delta: 0.5, gamma: 0.01, theta: -0.3, vega: 0.2, rho: 0.01 },
  });
  return {
    underlying: 'NIFTY', spot, spot_prev_close: spot,
    spot_anchor_contract: 'NIFTY_TEST_SPOT_ANCHOR', spot_source: 'futures',
    legs: [leg('NIFTY26JAN25000CE', 25000), leg('NIFTY26JAN25100CE', 25100)],
    payoff: [spot * 0.8, spot, spot * 1.2].map((s) => ({ spot: s, today_value: expTotal, expiry_value: expTotal })),
    risk: { breakevens: [] }, breakevens: [],
    pnl_at_spot: expTotal, exp_pnl_at_spot: expTotal,
    days_to_expiry: 4.8, iv: 0.2,
    aggregate_greeks: { delta: 1.0, gamma: 0.02, theta: -0.3, vega: 0.2, rho: 0.01 },
  };
}

test.describe('P&L value surfaces — NavStrip P pill and derivatives Legs (mocked APIs)', () => {
  test.beforeEach(async ({ page }) => {
    await loginAsAdmin(page);
    await mockMarketOpen(page);
  });

  /** P pill, Market slot (first .ps-agg-v of the first .ps-agg group). */
  function marketSlot(page) {
    return page.locator('.ps-strip').first().locator('.ps-agg').first().locator('.ps-agg-v').nth(0);
  }

  test('1-SSOT+UX: NavStrip P Market slot shows ₹2K for an exited overnight position (not 0)', async ({ page }) => {
    await mockPositions(page, [
      { ...BASE_OPT, tradingsymbol: 'NIFTY26JAN25100CE', quantity: 0, overnight_quantity: 50, realised: 2000, unrealised: 0, pnl: 2000, day_change_val: 0, instrument_token: 2 },
    ]);
    await page.goto('/pulse', { waitUntil: 'domcontentloaded' });
    await expect(page.locator('.ps-strip').first()).toBeVisible({ timeout: TIMEOUT });
    await expect(marketSlot(page)).toHaveText(/^₹?2K$/, { timeout: TIMEOUT });
  });

  test('2-SSOT: NavStrip P Market slot shows ₹2K for a new intraday position (overnight 0, no realised/unrealised, pnl 2000)', async ({ page }) => {
    await mockPositions(page, [
      { ...BASE_OPT, tradingsymbol: 'NIFTY26JAN25000CE', quantity: 50, overnight_quantity: 0, realised: 0, unrealised: 0, pnl: 2000, day_change_val: 0, instrument_token: 1 },
    ]);
    await page.goto('/pulse', { waitUntil: 'domcontentloaded' });
    await expect(page.locator('.ps-strip').first()).toBeVisible({ timeout: TIMEOUT });
    await expect(marketSlot(page)).toHaveText(/^₹?2K$/, { timeout: TIMEOUT });
  });

  test('3-UX: NavStrip P Market slot shows the baseline diff for an open overnight position (5000 − 3000 = ₹2K)', async ({ page }) => {
    await mockPositions(page, [
      { ...BASE_OPT, tradingsymbol: 'NIFTY26JAN25000CE', quantity: 50, overnight_quantity: 50, realised: 0, unrealised: 5000, pnl: 5000, prev_settlement_pnl: 3000, day_change_val: 2000, instrument_token: 1 },
    ]);
    await page.goto('/pulse', { waitUntil: 'domcontentloaded' });
    await expect(page.locator('.ps-strip').first()).toBeVisible({ timeout: TIMEOUT });
    await expect(marketSlot(page)).toHaveText(/^₹?2K$/, { timeout: TIMEOUT });
  });

  // Two-leg book: one open CE (unrealised 1487.5) and one exited CE
  // (realised 2000). Used by scenarios 4-6.
  const LEGS_BOOK = [
    { ...BASE_OPT, tradingsymbol: 'NIFTY26JAN25000CE', quantity: 50, overnight_quantity: 50, average_price: 180.5, last_price: 210.25, close_price: 190, prev_close: 190, realised: 0, unrealised: 1487.5, pnl: 1487.5, day_change_val: 1000, day_change_percentage: 5.4, instrument_token: 1 },
    { ...BASE_OPT, tradingsymbol: 'NIFTY26JAN25100CE', quantity: 0, overnight_quantity: 50, realised: 2000, unrealised: 0, pnl: 2000, day_change_val: 0, instrument_token: 2 },
  ];

  /** Legs grid header cell index for "EXP P&L", resolved from the header row. */
  async function expColumnIndex(page) {
    return page.locator('.cand-grid .cand-headrow > *').evaluateAll((cells) =>
      cells.findIndex((c) => /^\s*EXP\s+P&L/i.test(c.textContent ?? ''))
    );
  }

  test('4-SSOT: derivatives Legs grid shows the exited leg EXP P&L as 2K (realised P&L locked in, not dropped)', async ({ page }) => {
    await mockPositions(page, LEGS_BOOK);
    await page.goto('/admin/derivatives', { waitUntil: 'domcontentloaded' });
    const closedRow = page.locator('.cand-grid .cand-row', { hasText: 'NIFTY-JAN26-25100-CE' });
    await expect(closedRow).toBeVisible({ timeout: TIMEOUT });
    const idx = await expColumnIndex(page);
    expect(idx, 'EXP P&L header column must exist').toBeGreaterThanOrEqual(0);
    const cell = closedRow.locator('> *').nth(idx);
    await expect(cell).toHaveText(/^₹?2K$/);
  });

  test('5-Perf+SSOT: derivatives TOTAL row EXP P&L equals the sum of the per-leg EXP P&L cells', async ({ page }) => {
    await mockPositions(page, LEGS_BOOK);
    await page.goto('/admin/derivatives', { waitUntil: 'domcontentloaded' });
    const totalRow = page.locator('.cand-grid .cand-row.cand-row-total');
    await expect(totalRow).toBeVisible({ timeout: TIMEOUT });
    const idx = await expColumnIndex(page);
    expect(idx).toBeGreaterThanOrEqual(0);
    const legRows = page.locator('.cand-grid .cand-row:not(.cand-row-total)');
    await expect(legRows).toHaveCount(2);
    const legTexts = await legRows.evaluateAll((rows, i) => rows.map((r) => r.children[i]?.textContent?.trim()), idx);
    const totalText = await totalRow.locator('> *').nth(idx).textContent();
    expect(legTexts).toEqual(['1K', '2K']);
    // 1K + 2K rendered totals: the TOTAL cell must include the closed leg.
    expect(totalText?.trim()).toBe('3K');
  });

  test('6-Reuse: derivatives payoff "Exp P&L" stat shows the exact leg sum ₹3,488 once legs are ticked', async ({ page }) => {
    // The Exp pill reads the backend payoff curve at spot (OptionsPayoff
    // curveAtSpot.expiry_value). The backend curve carries only the OPEN legs
    // (open CE expiry value 1487.5); the page adds the exited leg's locked-in
    // realised 2000 as an expiry offset (_expiryPnlOffset), so the pill reads
    // the full legs total 1487.5 + 2000 = 3487.5 (₹3,488).
    const openLegsExpValue = LEGS_BOOK
      .filter((r) => r.quantity !== 0)
      .reduce((s, r) => s + (r.unrealised || 0), 0);
    const legsExpTotal = openLegsExpValue;
    // The strategy fetch resolves each leg's expiry from the instrument master,
    // so both legs must be listed there or no payoff request is ever sent.
    const items = [
      { s: 'NIFTY26JAN25000CE', e: 'NFO', t: 'CE', ls: 75, ts: 0.05, u: 'NIFTY', x: '2027-01-28', k: 25000 },
      { s: 'NIFTY26JAN25100CE', e: 'NFO', t: 'CE', ls: 75, ts: 0.05, u: 'NIFTY', x: '2027-01-28', k: 25100 },
    ];
    await mockDerivativesApi(page, { rows: LEGS_BOOK, items, strategy: legsStrategy(legsExpTotal) });
    await page.goto('/admin/derivatives?u=NIFTY', { waitUntil: 'domcontentloaded' });
    const checkbox = page.locator('.cand-grid .cand-row input[type="checkbox"]').first();
    await expect(checkbox).toBeVisible({ timeout: TIMEOUT });
    await checkbox.check();
    await expect(page.getByText(/Legs \(2\)/).first()).toBeVisible({ timeout: TIMEOUT });
    // 1487.5 (open CE, unrealised) + 2000 (exited CE, realised) = 3487.5 → ₹3,488.
    // 2026-12-20: the Exp P&L stat row moved into the Exp pill popup (or the
    // combined fallback row when the pill is off-view) — same single-sourced value.
    await expect.poll(async () => (await expFigures(page).catch(() => ({ exp: '' }))).exp, { timeout: TIMEOUT }).toMatch(/₹3,488/);
  });

  // ─────────────────────────────────────────────────────────────────
  // Static pins: the current implementation's contract, not its history.
  // ─────────────────────────────────────────────────────────────────
  test('7-Stale: nav.js baseDayPnlForPosition keeps the baseline-diff formula and the baseline-gap substitute', () => {
    const navJs = readFileSync(REPO + '/frontend/src/lib/data/nav.js', 'utf-8');
    const start = navJs.indexOf('export function baseDayPnlForPosition(');
    expect(start, 'baseDayPnlForPosition must be exported from nav.js').toBeGreaterThan(-1);
    const body = navJs.slice(start, navJs.indexOf('\n}', start));
    expect(body).toContain('if (isBaselineGap(p)) return baselineGapDayPnlSubstitute(p);');
    expect(body).toContain('const total    = currentTotalProfit(p);');
    expect(body).toContain('return total - base;');
    expect(navJs).toContain('export function baselineGapDayPnlSubstitute(');
    expect(navJs).toContain('return Number(p?.pnl) || 0;');
  });

  test('8-Stale: derivatives _legsExpPnlTotal sums enabled legs through one filter + valuer shell', () => {
    const derivJs = readFileSync(REPO + '/frontend/src/routes/(algo)/admin/derivatives/+page.svelte', 'utf-8');
    expect(derivJs).toContain('const _legsExpPnlTotal = $derived.by(() => _sumEnabledLegsExpPnl(_legExpPnlLive));');
    expect(derivJs).toContain('function _sumEnabledLegsExpPnl(');
    expect(derivJs).toContain('.filter(c => _isLegEnabled(c))');
    expect(derivJs).toContain('return v == null ? s : s + v;');
  });
});
