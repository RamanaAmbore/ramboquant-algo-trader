/**
 * derivatives_payoff_spot_stale_tick.spec.js
 *
 * Fix 3 (2026-12-14) — the Payoff chart's own spot stat had zero staleness
 * wiring: once a live tick ever arrived for the anchor contract backing
 * `spot`, it was trusted forever, with no indication if the feed later went
 * dead (e.g. a WebSocket subscription issue). This spec drives the SAME
 * per-symbol staleness threshold the rest of the app already uses
 * (`symbolStoreArbitration.js`'s `STALE_THRESHOLD_MS`, 75s — the identical
 * value `tickStaleness.svelte.js`/RefreshButton's "TICKS STALE" badge
 * enforces for the global stream watchdog) through the real page, writing
 * ticks via the SAME production write path (`window.__stores.
 * mergeSymbolUpdate`) the existing flash-fix specs already use.
 *
 * Strategy (mirrors tick_staleness_indicator.spec.js's own conventions):
 *   - page.clock.pauseAt(...) + runFor(...) to freeze and fast-forward
 *     time deterministically — no real 75s wait.
 *   - A fixed market-hours IST timestamp (same precedent as
 *     derivatives_payoff_stale_badge.spec.js / _freeze_cache_clear.spec.js)
 *     so isNseOpen()/isMcxOpen()'s time-of-day fallback reads "open" with
 *     no server-status mock needed.
 *   - The backend strategy-analytics response names a real anchor contract
 *     with `spot: 0` (no numeric fallback) — the ONLY way `payoffSpot` can
 *     show a value is a genuine live tick on that exact anchor symbol,
 *     which is the symbol Fix 3's own watcher (`_payoffSpotWatchSymbol`)
 *     tracks.
 *   - window.__stores.mergeSymbolUpdate(anchor, { ltp }, { ltp_ts }) to
 *     inject ticks with an explicit, clock-aware timestamp.
 *
 * Five quality dimensions:
 *  1. SSOT   — asserts the real rendered `[data-testid="payoff-spot-stale-
 *              badge"]`, driven by the real `isTimestampStale()` call this
 *              fix wires up — not a source grep.
 *  2. Perf   — one page load, fake-clock fast-forward (no real wait).
 *  3. Stale  — this is the exact gap the task found: OptionsPayoff.svelte
 *              had zero staleness wiring for its own tick; no existing
 *              spec covers it.
 *  4. Reuse  — the EXACT 75s threshold and `mergeSymbolUpdate` write path
 *              every other symbolStore-staleness spec in this app already
 *              uses; no new threshold, no new injection mechanism.
 *  5. UX     — confirms the badge clears the instant a fresh tick lands,
 *              not just that it CAN appear.
 *
 * Run:
 *   cd frontend && npx playwright test \
 *     e2e/derivatives_payoff_spot_stale_tick.spec.js \
 *     --project=chromium-desktop --workers=1
 */

import { test, expect } from '@playwright/test';
import { loginAsAdmin } from './fixtures/auth.js';

test.setTimeout(90_000);

const ACCOUNT = 'ZG0790';
const SYM = 'NATURALGAS26JUN400CE';
const UNDERLYING = 'NATURALGAS';
const ANCHOR = 'NATURALGAS26JUN_TEST_SPOT_ANCHOR';
const EXPIRY_ISO = '2026-06-18';
// Wednesday 10:00 IST — same precedent timestamp as the other Payoff specs
// (derivatives_payoff_stale_badge.spec.js, _freeze_cache_clear.spec.js) —
// reads as market-open via isNseOpen()/isMcxOpen()'s time-of-day fallback
// with no server-status mock needed.
const OPEN_TIME_ISO = '2026-06-10T10:00:00+05:30';
// STALE_THRESHOLD_MS (symbolStoreArbitration.js) is 75_000. Advance a bit
// past it so the 5s wall-clock poll (derivatives/+page.svelte's own
// `_staleCheckNow`) has landed at least once beyond the threshold.
const PAST_THRESHOLD_MS = 75_000 + 10_000;

function positionsBody(rows) {
  return { rows, summary: [], refreshed_at: new Date().toISOString(), source: 'snapshot', as_of: null };
}

async function mockEndpoints(page) {
  const row = {
    tradingsymbol: SYM, symbol: SYM, account: ACCOUNT,
    quantity: 1, average_price: 100, last_price: 120,
    pnl: 0, realised: 0, unrealised: 555,
    overnight_quantity: 1, day_buy_quantity: 0, day_sell_quantity: 0,
    day_buy_value: 0, day_sell_value: 0,
  };
  await page.route('**/api/positions**', (route) => {
    route.fulfill({ status: 200, contentType: 'application/json', body: JSON.stringify(positionsBody([row])) });
  });
  await page.route('**/api/instruments**', (route) => {
    route.fulfill({
      status: 200, contentType: 'application/json',
      body: JSON.stringify({
        cycle_date: '2026-06-01', count: 1,
        items: [{ s: SYM, e: 'MCX', t: 'CE', ls: 1, ts: 0.10, u: UNDERLYING, x: EXPIRY_ISO, k: 400 }],
      }),
    });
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
  // `spot: 0` — the ONLY way the chart's spot can resolve to a real value
  // is a live tick on the named anchor contract. No numeric fallback
  // exists here on purpose, so this test can never pass "by accident" via
  // the strategy.spot tier instead of the real tick path Fix 3 watches.
  await page.route('**/api/options/strategy-analytics**', (route) => {
    const pts = [320, 400, 480].map((spot) => ({ spot, today_value: 555, expiry_value: 555 }));
    route.fulfill({
      status: 200, contentType: 'application/json',
      body: JSON.stringify({
        underlying: UNDERLYING, spot: 0, spot_prev_close: 400,
        spot_anchor_contract: ANCHOR, spot_source: 'futures',
        legs: [{ symbol: SYM, qty: 1, strike: 400, opt_type: 'CE', greeks: { delta: 0.5, gamma: 0.01, theta: -0.3, vega: 0.2, rho: 0.01 } }],
        payoff: pts, risk: { breakevens: [400] }, breakevens: [400],
        pnl_at_spot: 555, exp_pnl_at_spot: 555,
        dte: 8, iv: 0.3, aggregate_greeks: { delta: 1.0, gamma: 0.01, theta: -0.3, vega: 0.2, rho: 0.01 },
      }),
    });
  });
  // No live SSE stream at all — every tick in this test is injected
  // explicitly via mergeSymbolUpdate for deterministic timestamps.
  await page.route('**/api/quotes/stream', (route) => route.abort());
  await page.route('**/api/quote/batch', (route) => {
    route.fulfill({ status: 200, contentType: 'application/json', body: JSON.stringify({ items: [] }) });
  });
}

/** Write a real tick through the production write path, with an explicit
 *  (clock-aware) ltp_ts, mirroring flash_fixes_2026_10_batch.spec.js's
 *  own writeLtp() helper. */
async function writeTick(page, sym, ltp) {
  await page.evaluate(
    ([s, v]) => {
      /** @type {any} */
      const stores = window.__stores;
      if (!stores?.mergeSymbolUpdate) throw new Error('window.__stores.mergeSymbolUpdate not found');
      stores.mergeSymbolUpdate(s, { ltp: v }, { ltp_ts: Date.now() });
    },
    [sym, ltp],
  );
}

test.describe('Payoff chart — spot stale-tick indicator (Fix 3, 2026-12-14)', () => {
  test('badge appears once the anchor contract\'s own tick goes stale, and clears the instant a fresh one lands', async ({ page }) => {
    // `_serverStatus` (startMarketStatusPoller, marketHours.js) takes
    // priority over isNseOpen()/isMcxOpen()'s time-of-day fallback once a
    // real /api/market/status poll lands — and that poll reflects the
    // REAL backend's actual current day, not this test's fake clock. Mock
    // it explicitly open so this test is deterministic regardless of what
    // day it genuinely is when this spec runs.
    await page.route('**/api/market/status', (route) => {
      route.fulfill({
        status: 200, contentType: 'application/json',
        body: JSON.stringify({ nse_open: true, mcx_open: true, any_open: true, is_holiday: false }),
      });
    });
    await page.clock.pauseAt(new Date(OPEN_TIME_ISO));
    await loginAsAdmin(page);
    await mockEndpoints(page);

    await page.goto(`/admin/derivatives?u=${UNDERLYING}`, { waitUntil: 'domcontentloaded' });

    const overlay = page.locator('.payoff-stats');
    const legsChip = overlay.locator('.ps-row', { has: page.locator('.ps-k', { hasText: 'LEGS' }) }).locator('.ps-v');
    await expect(legsChip).toHaveText('1', { timeout: 30_000 });

    // Before any tick: `spot` is null (no anchor tick, spot:0 has no
    // fallback) — the LTP row itself is absent, so there's nothing to
    // badge yet. Sanity check before injecting the first tick.
    await expect(overlay.locator('[data-testid="payoff-spot-stale-badge"]')).toHaveCount(0);

    // Inject the first tick on the anchor contract. The clock is PAUSED
    // (page.clock.pauseAt above) — a real-time `page.waitForTimeout()`
    // would never let the 250ms throttled `_bumpSnapTick()` setTimeout
    // (symbolStore.svelte.js) actually fire, so `payoffSpot`'s own
    // `$derived.by` would never re-evaluate. `page.clock.runFor()`
    // advances the VIRTUAL clock instead, which the throttle timer is
    // scheduled against.
    await writeTick(page, ANCHOR, 410);
    await page.clock.runFor(300);

    const ltpRow = overlay.locator('.ps-row', { has: page.locator('.ps-k', { hasText: 'LTP' }) });
    await expect(ltpRow.locator('.ps-v')).toContainText('410', { timeout: 10_000 });

    // Fresh tick — no stale badge yet.
    await expect(overlay.locator('[data-testid="payoff-spot-stale-badge"]')).toHaveCount(0);

    // Advance well past the 75s threshold with no new tick — the 5s
    // wall-clock poll (`_staleCheckNow`) should flip the badge on.
    await page.clock.runFor(PAST_THRESHOLD_MS);
    await page.waitForTimeout(100); // let the Svelte scheduler flush the DOM

    await expect(overlay.locator('[data-testid="payoff-spot-stale-badge"]')).toBeVisible({ timeout: 10_000 });
    // LTP value itself is unchanged — staleness is a marker, not a blank.
    await expect(ltpRow.locator('.ps-v')).toContainText('410');

    // A fresh tick clears the badge immediately.
    await writeTick(page, ANCHOR, 415);
    await page.clock.runFor(300);

    await expect(ltpRow.locator('.ps-v')).toContainText('415', { timeout: 10_000 });
    await expect(overlay.locator('[data-testid="payoff-spot-stale-badge"]')).toHaveCount(0);
  });

  test('no stale badge while the market is closed, even with an old tick', async ({ page }) => {
    // Sunday — isNseOpen()/isMcxOpen()'s time-of-day fallback would read
    // false via the weekday check on its own, but `_serverStatus`
    // (startMarketStatusPoller, marketHours.js) takes priority whenever a
    // real /api/market/status poll has landed — and that poll reflects
    // the REAL backend's actual current day, not this test's fake clock.
    // Mock it explicitly closed so the gate is deterministic regardless
    // of what day it genuinely is when this spec runs.
    await page.route('**/api/market/status', (route) => {
      route.fulfill({
        status: 200, contentType: 'application/json',
        body: JSON.stringify({ nse_open: false, mcx_open: false, any_open: false, is_holiday: false }),
      });
    });
    await page.clock.pauseAt(new Date('2026-06-14T10:00:00+05:30'));
    await loginAsAdmin(page);
    await mockEndpoints(page);

    await page.goto(`/admin/derivatives?u=${UNDERLYING}`, { waitUntil: 'domcontentloaded' });

    const overlay = page.locator('.payoff-stats');
    const legsChip = overlay.locator('.ps-row', { has: page.locator('.ps-k', { hasText: 'LEGS' }) }).locator('.ps-v');
    await expect(legsChip).toHaveText('1', { timeout: 30_000 });

    await writeTick(page, ANCHOR, 410);
    await page.clock.runFor(300);

    await page.clock.runFor(PAST_THRESHOLD_MS);
    await page.waitForTimeout(100);

    // Closed market — a quiet overnight/weekend feed is not a staleness
    // DEFECT; the badge must stay hidden regardless of tick age.
    await expect(overlay.locator('[data-testid="payoff-spot-stale-badge"]')).toHaveCount(0);
  });
});
