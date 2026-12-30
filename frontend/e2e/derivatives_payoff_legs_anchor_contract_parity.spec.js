/**
 * derivatives_payoff_legs_anchor_contract_parity.spec.js
 *
 * Operator instruction (2026-12-01): "whatever you show in payoff layover
 * for underlying price, show it in position legs of derivatives too and
 * snapshot and other places. It should be consistent across."
 *
 * GOLD/GOLDM/SILVER/SILVERM futures trade on a wider settlement cycle than
 * their options — a held December GOLD option's real pricing anchor is a
 * FEBRUARY future (`underlying_anchor_contract` on the backend's
 * `PositionRow`, sibling to the existing `underlying_ltp`), never the
 * naive front-month (December) future. Before this fix, the Payoff
 * overlay's marker (via `strategy.spot_anchor_contract`, backend-resolved)
 * priced off the real Feb anchor while the Legs grid's underlying-anchor
 * row, the Snapshot grid row, and NavStrip/Pulse all independently
 * resolved front-month — a real but WRONG contract for this purpose.
 *
 * Fix: `resolveUnderlying.js:pickHeldAnchorContract`/
 * `resolveDisplayUnderlyingTs` resolve a held underlying's DISPLAY symbol
 * from its own position row's `underlying_anchor_contract` (first-match
 * simplification, flagged in that function's own docstring), consumed by
 * `_undLive`'s per-root loop, `resolveUnderlyingSpotTriple` (feeds the
 * Legs anchor row), the Snapshot on-screen row and its CSV export, and
 * (separately) `computeRootSpotCache`/`getUnderlyingSpot` for NavStrip/
 * Pulse. `resolveAnchorContractSpot` is the shared live-tick-first core
 * extracted from the Payoff overlay's own `payoffSpot` $derived.by.
 *
 * Test strategy: the position's real anchor (GOLD26FEBFUT) and the naive
 * front-month (GOLD26DECFUT) are DELIBERATELY different contracts. Only
 * the ANCHOR's SSE tick is armed (149800); `strategy.spot` (the Tier-2
 * fallback reached only when no live tick exists yet, on EITHER the right
 * or the wrong contract) is set to a THIRD, distinct value (148000) so a
 * regression that resolves the wrong symbol is exposed as a value
 * mismatch between the two surfaces, or a value that doesn't match the
 * armed anchor tick — not merely "both surfaces agree with each other on
 * something" (which could pass trivially if both regressed identically).
 *
 * Five quality dimensions:
 *  1. SSOT   — both the Payoff chart's spot stat (`.ps-v`) and the Legs
 *              anchor row's LTP cell must read the exact same numeric
 *              value — proof the two surfaces price off ONE resolved
 *              contract, not two independent resolutions that happen to
 *              agree.
 *  2. Perf   — one page load, a single armed SSE tick frame.
 *  3. Stale  — negative control: a CRUDEOIL-shaped monthly-cycle root
 *              (unaffected by this fix) still resolves front-month,
 *              covered by the Vitest unit suite (resolveUnderlying.test.js)
 *              alongside this file, not duplicated here.
 *  4. Reuse  — mocks the same REST endpoints every other derivatives spec
 *              uses (see derivatives_legs_anchor_row_cell_parity.spec.js's
 *              `_setup` for the proven pattern), reusing its exact
 *              `_ceRow`-style fixture shape.
 *  5. UX     — both values render through the app's standard `priceFmt`
 *              (Indian grouping) — this spec normalises to a plain number
 *              before comparing, so it does not assert any formatting
 *              detail, only numeric agreement.
 *
 * Run:
 *   cd frontend && npx playwright test \
 *     e2e/derivatives_payoff_legs_anchor_contract_parity.spec.js \
 *     --project=chromium-desktop --workers=1
 */

import { test, expect } from '@playwright/test';
import { loginAsAdmin } from './fixtures/auth.js';

test.setTimeout(60_000);

const UNDERLYING = 'GOLD';
const ACCOUNT = 'ZG0790';
const OPTION_SYM = 'GOLD26DEC150000CE';
const FRONT_MONTH_FUT = 'GOLD26DECFUT';   // naive (WRONG) resolution
const REAL_ANCHOR_FUT = 'GOLD26FEBFUT';   // real settlement-cycle anchor
const ANCHOR_TICK_LTP = 149800;           // Tier 1: live tick on the real anchor
const STRATEGY_SPOT_FALLBACK = 148000;    // Tier 2: distinct decoy value
const ANCHOR_QUOTE_CLOSE = 148800;        // broker quote close (bypassed when held)
const HELD_PREV_CLOSE = 150000;           // held row's settlement prev_close (#186)

function _futRow() {
  return {
    ..._ceRow(), tradingsymbol: REAL_ANCHOR_FUT, symbol: REAL_ANCHOR_FUT, strike: undefined,
    underlying_anchor_contract: null, underlying_ltp: null,
    average_price: 149000, last_price: ANCHOR_TICK_LTP, prev_close: HELD_PREV_CLOSE,
  };
}

function _ceRow() {
  return {
    tradingsymbol: OPTION_SYM, symbol: OPTION_SYM, exchange: 'MCX',
    quantity: 1, opening_quantity: 1, overnight_quantity: 1,
    day_buy_quantity: 0, day_sell_quantity: 0, day_sell_value: 0,
    average_price: 150.0, last_price: 160.0, close_price: 145.0,
    pnl: 750.0, day_change_val: 750.0, unrealised_pnl: 750.0, realised_pnl: 0,
    account: ACCOUNT, source: 'live', strike: 150000,
    // The field under test — sibling to underlying_ltp on PositionRow.
    underlying_anchor_contract: REAL_ANCHOR_FUT,
    underlying_ltp: STRATEGY_SPOT_FALLBACK, // poll-frozen fallback, distinct from the tick
  };
}

async function _setup(page, { extraRows = [], quoted = true, heldLtp = STRATEGY_SPOT_FALLBACK, optionAnchor = REAL_ANCHOR_FUT } = {}) {
  await loginAsAdmin(page);
    // Pin the browser clock to a weekday inside NSE+MCX hours: the app's per-exchange gate
    // (quoteStream's market watcher) closes the live SSE stream whenever BOTH markets are
    // closed, so a tick-driven spec is only deterministic at a market-open instant.
    await page.clock.setFixedTime(new Date('2026-12-16T11:00:00+05:30'));
  const rows = [{ ..._ceRow(), underlying_ltp: heldLtp, underlying_anchor_contract: optionAnchor }, ...extraRows];
  // Broker quote close: the anchor's own, and a decoy on the front month.
  await page.route('**/api/quote/batch**', (route) => {
    route.fulfill({ status: 200, contentType: 'application/json', body: JSON.stringify({ items: !quoted ? [] : [
      { exchange: 'MCX', tradingsymbol: REAL_ANCHOR_FUT, ltp: ANCHOR_TICK_LTP, close: ANCHOR_QUOTE_CLOSE },
      { exchange: 'MCX', tradingsymbol: FRONT_MONTH_FUT, ltp: 144000, close: 143000 },
    ] }) });
  });
  const instruments = [
    { s: OPTION_SYM, e: 'MCX', t: 'CE', ls: 1, ts: 1, u: UNDERLYING, x: '2026-12-29', k: 150000 },
    { s: FRONT_MONTH_FUT, e: 'MCX', t: 'FUT', ls: 1, ts: 1, u: UNDERLYING, x: '2026-12-31' },
    { s: REAL_ANCHOR_FUT, e: 'MCX', t: 'FUT', ls: 1, ts: 1, u: UNDERLYING, x: '2027-02-26' },
  ];
  await page.route('**/api/positions**', (route) => {
    route.fulfill({ status: 200, contentType: 'application/json', body: JSON.stringify({ rows, summary: [], refreshed_at: new Date().toISOString(), source: 'snapshot', as_of: null }) });
  });
  await page.route('**/api/instruments**', (route) => {
    route.fulfill({ status: 200, contentType: 'application/json', body: JSON.stringify({ cycle_date: '2026-12-01', count: instruments.length, items: instruments }) });
  });
  await page.route('**/api/holdings**', (route) => {
    route.fulfill({ status: 200, contentType: 'application/json', body: JSON.stringify({ rows: [], summary: [], refreshed_at: new Date().toISOString(), source: 'snapshot', as_of: null }) });
  });
  await page.route('**/api/watchlist**', (route) => {
    route.fulfill({ status: 200, contentType: 'application/json', body: JSON.stringify({ watchlists: [], symbols: [] }) });
  });

  // Pin "no sim running": the page reads the REAL /api/simulator/status and a sim
  // started on the shared dev backend flips it into SIM mode (mock book ignored).
  await page.route('**/api/simulator/status**', (route) => {
    route.fulfill({ status: 200, contentType: 'application/json', body: JSON.stringify({ active: false }) });
  });
  await page.route('**/api/options/strategy-analytics**', (route) => {
    const body = route.request().postDataJSON();
    const _greeks = { delta: 0.5, gamma: 0.01, theta: -0.3, vega: 0.2, rho: 0.01 };
    route.fulfill({
      status: 200, contentType: 'application/json',
      body: JSON.stringify({
        underlying: UNDERLYING,
        // Tier-2 fallback value — deliberately distinct from the armed
        // anchor tick, so a resolution regression is exposed as a
        // mismatch, not a coincidental match.
        spot: STRATEGY_SPOT_FALLBACK, spot_prev_close: 147500,
        legs: (body?.legs ?? []).map((l) => ({ ...l, greeks: _greeks })),
        payoff: [
          { spot: 145000, today_value: -500, expiry_value: -500 },
          { spot: 150000, today_value: 750, expiry_value: 750 },
          { spot: 155000, today_value: 2000, expiry_value: 2000 },
        ],
        risk: { breakevens: [149000] }, breakevens: [149000],
        pnl_at_spot: 750, exp_pnl_at_spot: 750,
        dte: 28, iv: 0.16, aggregate_greeks: _greeks,
        // Backend's own resolved anchor for the Payoff marker — the REAL
        // anchor, same contract the position row's underlying_anchor_
        // contract carries (the two sides of this fix must agree).
        spot_anchor_contract: REAL_ANCHOR_FUT,
      }),
    });
  });
  // SSE quote stream — a single tick on the REAL anchor contract only.
  // No tick is ever sent for the front-month decoy — if either surface
  // resolved the wrong symbol, it would fall through to the Tier-2
  // strategy.spot decoy value instead of this tick.
  await page.route('**/api/quotes/stream', (route) => {
    const frame = `event: tick\ndata: ${JSON.stringify({ sym: REAL_ANCHOR_FUT, ltp: ANCHOR_TICK_LTP })}\n\n`;
    route.fulfill({ status: 200, contentType: 'text/event-stream', body: quoted ? frame : 'event: heartbeat\ndata: {}\n\n' });
  });
  await page.goto(`/admin/derivatives?u=${UNDERLYING}`, { waitUntil: 'domcontentloaded', timeout: 30_000 });
  await expect(page.locator('#opt-legs-view')).toBeVisible({ timeout: 20_000 });
  await expect(page.locator('.cand-row-underlying-anchor').first()).toBeVisible({ timeout: 20_000 });
}

/** Strip currency/formatting characters and parse to a plain number. */
function _num(text) {
  return Number(String(text || '').replace(/[^\d.-]/g, ''));
}

test.describe('Derivatives — Payoff overlay / Legs anchor row price consistency (2026-12-01)', () => {
  test('Payoff overlay spot and Legs anchor-row LTP agree on the REAL anchor contract tick, not front-month', async ({ page }) => {
    await _setup(page);

    // Give the SSE tick + reactive chain a moment to settle.
    await page.waitForTimeout(2_000);

    const payoffSpotText = await page.locator('.payoff-stats .ps-row').first().locator('.ps-v').textContent();
    const anchorRow = page.locator('.cand-row-underlying-anchor').first();
    const anchorLtpText = await anchorRow.locator('.tf-cell').first().textContent();

    const payoffSpotVal = _num(payoffSpotText);
    const anchorLtpVal = _num(anchorLtpText);

    // Both surfaces must show the armed anchor tick — not the decoy
    // Tier-2 strategy.spot fallback, and not each other's independent
    // (possibly also-wrong) value by coincidence.
    expect(payoffSpotVal, `Payoff overlay spot "${payoffSpotText}" must equal the real anchor tick ${ANCHOR_TICK_LTP}`).toBeCloseTo(ANCHOR_TICK_LTP, 0);
    expect(anchorLtpVal, `Legs anchor-row LTP "${anchorLtpText}" must equal the real anchor tick ${ANCHOR_TICK_LTP}`).toBeCloseTo(ANCHOR_TICK_LTP, 0);

    // Direct cross-surface parity — the actual "consistent across" claim.
    expect(anchorLtpVal, 'Payoff overlay and Legs anchor row must show the IDENTICAL price').toBeCloseTo(payoffSpotVal, 0);

    // Neither must have silently regressed to the Tier-2 decoy value.
    expect(payoffSpotVal).not.toBeCloseTo(STRATEGY_SPOT_FALLBACK, 0);
    expect(anchorLtpVal).not.toBeCloseTo(STRATEGY_SPOT_FALLBACK, 0);
  });
});

// #186: overlay, Snapshot grid and Legs grid show one LTP and one Chg % — the
// held settlement basis when the anchor future is held, the anchor's quote
// close when it is not.
test.describe('Derivatives — overlay Chg % equals the grids (#186)', () => {
  for (const c of [
    { name: 'anchor future held', extraRows: () => [_futRow()], basis: HELD_PREV_CLOSE },
    { name: 'anchor future not held', extraRows: () => [], basis: ANCHOR_QUOTE_CLOSE },
    // The held rows name no anchor, or another one: the strategy's pricing
    // future is still the one contract all three show.
    { name: 'only the anchor future held, option names no anchor', extraRows: () => [_futRow()], basis: HELD_PREV_CLOSE, optionAnchor: null },
    { name: 'held option anchored on another month', extraRows: () => [], basis: ANCHOR_QUOTE_CLOSE, optionAnchor: 'GOLD26APRFUT' },
  ]) {
    test(`${c.name}: identical LTP and Chg % on all three`, async ({ page }) => {
      await _setup(page, { extraRows: c.extraRows(), ...('optionAnchor' in c ? { optionAnchor: c.optionAnchor } : {}) });
      const want = Number((((ANCHOR_TICK_LTP - c.basis) / c.basis) * 100).toFixed(2));
      const overlay = page.locator('.payoff-stats .ps-row .ps-v');
      const anchorRow = page.locator('.cand-row-underlying-anchor').first();
      const snapRow = page.locator('.byund-row', { has: page.locator('.byund-und', { hasText: /^GOLD$/ }) }).first();
      const read = async () => ({
        overlay: [_num(await overlay.nth(0).textContent()), _num(await overlay.nth(1).textContent())],
        legs: [_num(await anchorRow.locator('.tf-cell').first().textContent()), _num(await anchorRow.locator('.cand-anchor-chg-sep').textContent())],
        snapshot: [_num(await snapRow.locator('span.num').nth(0).textContent()), _num(await snapRow.locator('.byund-chg-sep').textContent())],
      });
      const same = [ANCHOR_TICK_LTP, want];
      await expect.poll(read, { timeout: 20_000 }).toEqual({ overlay: same, legs: same, snapshot: same });
    });
  }

  test('anchor with no tick or quote: overlay shows the grids\' price and no Chg %', async ({ page }) => {
    const POLL_LTP = 147900; // held row's underlying_ltp, distinct from strategy.spot
    await _setup(page, { quoted: false, heldLtp: POLL_LTP });
    const overlay = page.locator('.payoff-stats .ps-row .ps-v');
    const anchorRow = page.locator('.cand-row-underlying-anchor').first();
    await expect.poll(async () => _num(await overlay.nth(0).textContent()), { timeout: 20_000 }).toBe(POLL_LTP);
    await expect.poll(async () => _num(await anchorRow.locator('.tf-cell').first().textContent())).toBe(POLL_LTP);
    await expect(anchorRow.locator('.cand-anchor-chg-sep')).toHaveText('—');
    await expect(page.locator('.payoff-stats .ps-k', { hasText: 'Chg %' })).toHaveCount(0);
  });
});
