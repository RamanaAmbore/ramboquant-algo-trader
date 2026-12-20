/**
 * derivatives_payoff_spot_three_state.spec.js
 *
 * Fix 1 (2026-12-14) — the Payoff chart's spot pill used to silently hide
 * whenever `payoffSpot` resolved to `undefined`, making "still loading",
 * "fetch failed" and "genuinely has no spot for this underlying" all look
 * identical (a blank pill with no indication of why). This spec drives the
 * three new states (`spotState` on OptionsPayoff.svelte, resolved by
 * `resolvePayoffSpotState()` in resolveUnderlying.js) through the real page,
 * not a synthetic component harness.
 *
 * Three scenarios, three tests:
 *
 *  1. 'unavailable' — a single, successful fetch for the current underlying
 *     whose own backend response is genuinely degenerate (anchor contract
 *     set, but no live tick AND `spot: 0`). The curve renders (real payoff
 *     data); the SPOT row stays blank, exactly as before this fix — no
 *     loading/error markers. This is the control: confirms the fix does
 *     NOT add noise to the one case that's supposed to stay quiet.
 *
 *  2. 'error' — same underlying, same cached curve, but the operator clicks
 *     Refresh and the SECOND `strategy-analytics` call returns 500. The
 *     strategy object itself is untouched by a failed fetch (never nulled),
 *     so `spot` stays exactly as degenerate as scenario 1 — the only new
 *     signal is `_stratFails > 0`, which must flip the pill to the error
 *     state.
 *
 *  3. 'loading' — the operator switches to a SECOND, unheld underlying
 *     (zero F&O legs there), which wipes `strategy` to null (the existing
 *     zero-enabled-legs wipe in loadStrategy()), then switches BACK to the
 *     first underlying while its refetch is deliberately held open. The
 *     cached per-root snapshot (`_payoffSnapshotByRoot`) still supplies the
 *     curve; `strategy` being null (not yet re-fetched) is what must flip
 *     the pill to the loading state, distinct from both scenarios above.
 *
 * Five quality dimensions:
 *  1. SSOT   — asserts the real rendered `data-testid` markers this fix
 *              adds, driven by the actual reactive state transition on the
 *              real page, not a source grep.
 *  2. Perf   — one page load per test (scenario 3 adds one in-page
 *              underlying switch — no reload), no polling loops.
 *  3. Stale  — this is the exact gap the task found: no existing spec
 *              distinguishes "fetch failed" / "still loading" / "no spot"
 *              on the Payoff chart at all; all three looked identical.
 *  4. Reuse  — mocks the same REST endpoints every other derivatives spec
 *              uses (positions/instruments/holdings/watchlist/strategy-
 *              analytics), and the Select-combobox switch helper from
 *              derivatives_legs_fullscreen_fill.spec.js's own
 *              `pickUnderlyingWithLegs` pattern.
 *  5. UX     — the three states are mutually exclusive on screen (never
 *              two markers visible at once), and the 'unavailable' case
 *              stays exactly as quiet as before this fix.
 *
 * Run:
 *   cd frontend && npx playwright test \
 *     e2e/derivatives_payoff_spot_three_state.spec.js \
 *     --project=chromium-desktop --workers=1
 */

import { test, expect } from '@playwright/test';
import { loginAsAdmin } from './fixtures/auth.js';

test.setTimeout(90_000);

const ACCOUNT = 'ZG0790';
const SYM = 'NATURALGAS26JUN400CE';
const UNDERLYING = 'NATURALGAS';
const SECOND_UNDERLYING = 'NIFTY'; // POPULAR_UNDERLYINGS[0] — unheld, no F&O legs
const EXPIRY_ISO = '2026-06-18';
const FIXED_TIME_ISO = '2026-06-10T10:00:00+05:30';

function positionsBody(rows) {
  return { rows, summary: [], refreshed_at: new Date().toISOString(), source: 'snapshot', as_of: null };
}

async function blockLiveTicksAndQuotes(page) {
  await page.route('**/api/quotes/stream', (route) => route.abort());
  await page.routeWebSocket('**/ws/performance', (ws) => ws.close());
  await page.routeWebSocket('**/ws/algo', (ws) => ws.close());
  // No live tick AND no cached batch quote for any root — the only path
  // left for `payoffSpot` to resolve is the strategy-analytics response
  // itself (its own `spot`/`spot_anchor_contract` fields).
  await page.route('**/api/quote/batch', (route) => {
    route.fulfill({ status: 200, contentType: 'application/json', body: JSON.stringify({ items: [] }) });
  });
}

function degenerateStrategyBody() {
  // A real curve (payoff/legs/risk all present — Snapshot/Legs/Exp P&L
  // keep working), but a spot that cannot resolve to anything: an anchor
  // contract is named (so the no-anchor Tier 1b branch is never tried) yet
  // `spot: 0` fails every numeric-fallback check, and no live tick exists
  // anywhere (blocked above).
  const pts = [320, 400, 480].map((spot) => ({ spot, today_value: 555, expiry_value: 555 }));
  return {
    underlying: UNDERLYING, spot: 0, spot_prev_close: 400,
    spot_anchor_contract: `${UNDERLYING}_TEST_SPOT_ANCHOR`, spot_source: 'futures',
    legs: [{ symbol: SYM, qty: 1, strike: 400, opt_type: 'CE', greeks: { delta: 0.5, gamma: 0.01, theta: -0.3, vega: 0.2, rho: 0.01 } }],
    payoff: pts, risk: { breakevens: [400] }, breakevens: [400],
    pnl_at_spot: 555, exp_pnl_at_spot: 555,
    dte: 8, iv: 0.3, aggregate_greeks: { delta: 1.0, gamma: 0.01, theta: -0.3, vega: 0.2, rho: 0.01 },
  };
}

async function mockStaticEndpoints(page) {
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
}

/** None of the three on-screen markers from this fix are present. */
async function expectNoSpotStateMarkers(overlay) {
  await expect(overlay.locator('[data-testid="payoff-spot-row-loading"]')).toHaveCount(0);
  await expect(overlay.locator('[data-testid="payoff-spot-row-error"]')).toHaveCount(0);
}

test.describe('Payoff chart — spot three-state display (Fix 1, 2026-12-14)', () => {
  test('unavailable: a genuinely degenerate backend spot renders the curve with no loading/error marker (control)', async ({ page }) => {
    await page.clock.install({ time: new Date(FIXED_TIME_ISO) });
    await loginAsAdmin(page);
    await blockLiveTicksAndQuotes(page);
    await mockStaticEndpoints(page);
    await page.route('**/api/options/strategy-analytics**', (route) => {
      route.fulfill({ status: 200, contentType: 'application/json', body: JSON.stringify(degenerateStrategyBody()) });
    });

    await page.goto(`/admin/derivatives?u=${UNDERLYING}`, { waitUntil: 'domcontentloaded' });

    const overlay = page.locator('.payoff-stats');
    await expect(overlay).toBeVisible({ timeout: 20_000 });
    // The curve itself is real — legCount row confirms the strategy data
    // landed, not the "Pick legs"/"No payoff data" empty states.
    const legsChip = overlay.locator('.ps-row', { has: page.locator('.ps-k', { hasText: 'LEGS' }) }).locator('.ps-v');
    await expect(legsChip).toHaveText('1', { timeout: 30_000 });

    await expectNoSpotStateMarkers(overlay);
    // The LTP row itself must also be absent — spot never resolved, and
    // this is the ONE case that should still render nothing extra.
    await expect(overlay.locator('.ps-row', { has: page.locator('.ps-k', { hasText: 'LTP' }) })).toHaveCount(0);
  });

  test('error: a confirmed refetch failure flips the pill to the error state, curve stays visible from the earlier successful fetch', async ({ page }) => {
    await page.clock.install({ time: new Date(FIXED_TIME_ISO) });
    await loginAsAdmin(page);
    await blockLiveTicksAndQuotes(page);
    await mockStaticEndpoints(page);

    // An explicit flag, flipped only AFTER the initial successful load is
    // confirmed on screen — not a raw call counter. The page can issue more
    // than one request around mount (the initial load effect and the
    // selectedUnderlying-watcher effect can both fire near-simultaneously);
    // every one of THOSE must succeed so the test's own setup is
    // deterministic regardless of exactly how many calls that takes. Only
    // a call made after the explicit Refresh click below is made to fail.
    let failFromNow = false;
    await page.route('**/api/options/strategy-analytics**', (route) => {
      if (failFromNow) {
        route.fulfill({ status: 500, contentType: 'application/json', body: JSON.stringify({ error: 'synthetic failure' }) });
      } else {
        route.fulfill({ status: 200, contentType: 'application/json', body: JSON.stringify(degenerateStrategyBody()) });
      }
    });

    await page.goto(`/admin/derivatives?u=${UNDERLYING}`, { waitUntil: 'domcontentloaded' });

    const overlay = page.locator('.payoff-stats');
    const legsChip = overlay.locator('.ps-row', { has: page.locator('.ps-k', { hasText: 'LEGS' }) }).locator('.ps-v');
    await expect(legsChip).toHaveText('1', { timeout: 30_000 });
    await expectNoSpotStateMarkers(overlay); // scenario 1's baseline, confirmed first

    // Trigger the refetch the same way the operator would — the page's own
    // Refresh button (same helper used by derivatives_payoff_freeze_cache_
    // clear.spec.js), which calls loadStrategy({force:true}).
    failFromNow = true;
    const refreshBtn = page.locator('button[aria-label*="derivatives"]').first();
    await refreshBtn.click();

    const errorRow = overlay.locator('[data-testid="payoff-spot-row-error"]');
    // The failure is "confirmed" only by a response of the CURRENT load generation: a response
    // that lands after a newer load superseded it is dropped, and with several workers the
    // click can race exactly that. Drive the page's own 5s refetch cadence on the (fake) clock
    // and re-assert until a failing response is accepted — no real-time sleeping.
    await expect(async () => {
      await page.clock.runFor(6_000);
      await expect(errorRow).toBeVisible({ timeout: 2_000 });
    }).toPass({ timeout: 40_000 });
    await expect(overlay.locator('[data-testid="payoff-spot-row-loading"]')).toHaveCount(0);
    // The curve must still be showing — a failed refetch never blanks the
    // last-good data, only the spot pill's own state changes.
    await expect(legsChip).toHaveText('1');
  });

  test('loading: switching away and back (with the refetch held open) shows the loading state, distinct from error and unavailable', async ({ page }) => {
    await page.clock.install({ time: new Date(FIXED_TIME_ISO) });
    await loginAsAdmin(page);
    await blockLiveTicksAndQuotes(page);
    await mockStaticEndpoints(page);

    // Same explicit-flag pattern as the 'error' test above — any number of
    // calls before the flag flips succeed, so the initial setup is
    // deterministic regardless of how many near-simultaneous requests the
    // page's own mount effects issue.
    let holdFromNow = false;
    /** @type {((value: any) => void) | null} */
    let releaseHeldCall = null;
    await page.route('**/api/options/strategy-analytics**', async (route) => {
      if (!holdFromNow) {
        route.fulfill({ status: 200, contentType: 'application/json', body: JSON.stringify(degenerateStrategyBody()) });
        return;
      }
      // Held open until the test explicitly releases it — simulates
      // "still in flight," never resolving during the loading-state
      // assertion.
      await new Promise((resolve) => { releaseHeldCall = resolve; });
      route.fulfill({ status: 200, contentType: 'application/json', body: JSON.stringify(degenerateStrategyBody()) });
    });

    await page.goto(`/admin/derivatives?u=${UNDERLYING}`, { waitUntil: 'domcontentloaded' });

    const overlay = page.locator('.payoff-stats');
    const legsChip = overlay.locator('.ps-row', { has: page.locator('.ps-k', { hasText: 'LEGS' }) }).locator('.ps-v');
    await expect(legsChip).toHaveText('1', { timeout: 30_000 });
    await expectNoSpotStateMarkers(overlay); // caches this root's snapshot
    holdFromNow = true;

    // Switch to a second, unheld underlying — zero F&O legs there wipes
    // `strategy` to null via loadStrategy()'s existing zero-enabled-legs
    // guard (the same code path derivatives_payoff_freeze_cache_clear.spec.js
    // exercises via expired legs instead).
    const trigger = page.locator('#opt-und');
    await trigger.click();
    const search = page.locator('.rbq-select-search-input');
    if (await search.isVisible().catch(() => false)) {
      await search.fill(SECOND_UNDERLYING);
    }
    const secondOption = page.locator('li[role="option"]', { hasText: SECOND_UNDERLYING }).first();
    await expect(secondOption).toBeVisible({ timeout: 10_000 });
    await secondOption.click();
    await expect(trigger.locator('.rbq-select-label')).toHaveText(SECOND_UNDERLYING, { timeout: 10_000 });

    // Switch back — this fires the SECOND strategy-analytics call, held
    // open above.
    await trigger.click();
    const search2 = page.locator('.rbq-select-search-input');
    if (await search2.isVisible().catch(() => false)) {
      await search2.fill(UNDERLYING);
    }
    const firstOption = page.locator('li[role="option"]', { hasText: UNDERLYING }).first();
    await expect(firstOption).toBeVisible({ timeout: 10_000 });
    await firstOption.click();
    await expect(trigger.locator('.rbq-select-label')).toHaveText(UNDERLYING, { timeout: 10_000 });

    const loadingRow = overlay.locator('[data-testid="payoff-spot-row-loading"]');
    await expect(loadingRow).toBeVisible({ timeout: 15_000 });
    await expect(overlay.locator('[data-testid="payoff-spot-row-error"]')).toHaveCount(0);
    // The cached curve from the FIRST successful load is still showing —
    // loading the spot never blanks a last-good curve.
    await expect(legsChip).toHaveText('1');

    // Release the held fetch so the test doesn't leak a pending route
    // handler into the next test.
    releaseHeldCall?.(undefined);
  });
});
