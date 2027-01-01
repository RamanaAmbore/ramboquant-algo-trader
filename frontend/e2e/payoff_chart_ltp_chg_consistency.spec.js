/**
 * payoff_chart_ltp_chg_consistency.spec.js
 *
 * Phase-1 symbolStore enforcement (see PLAN.md / docs/reference/frontend-ui.md "Single
 * arbitrated source per field"): the store must never expose two
 * related fields (`ltp`, `day_change`/`day_change_pct`) that were
 * computed from different cross-channel pairings. The reported bug this
 * guards was literally "Payoff chart LTP frozen while Chg% keeps
 * moving" — caused by the `ltp` one-way staleness ratchet (a dead WS
 * feed could permanently lock out a fresher REST write for `ltp`, while
 * `close`/`day_change_pct` kept updating from REST normally).
 *
 * This is a lighter-weight regression than reproducing a genuine
 * dead-WS-feed scenario in e2e (not practical here — would need a real
 * backend ticker outage). Instead: across a short sequence of live
 * ticks, whenever the chart's displayed Chg% readout changes between
 * two consecutive samples, the LTP readout must ALSO have changed
 * between those same two samples.
 *
 * Deliberately NOT a strict "LTP and Chg% always derive from the exact
 * same formula" assertion — the Payoff chart's own Chg%/day_pct value
 * flows through `underlyingSpotStore`/the payoff-spot tier chain
 * (`derivatives/+page.svelte`), which PLAN.md explicitly scopes OUT of
 * this symbolStore-only phase. A strict parity check could fail for
 * reasons this phase doesn't touch; this weaker "never one frozen while
 * the other moves" invariant is what the original bug report actually
 * described, and is what this phase's `symbolStore.svelte.js` /
 * `symbolStoreArbitration.js` fix targets.
 *
 * Harness mirrors options_payoff_chg_flash_direction.spec.js's SSE-mock
 * idiom (`**\/api/quotes/stream` fulfilled per-poll from `state.tickLtp`).
 *
 * Run:
 *   cd frontend && npx playwright test e2e/payoff_chart_ltp_chg_consistency.spec.js \
 *   --project=chromium-desktop --workers=1
 */

import { test, expect } from '@playwright/test';
import { loginAsAdmin } from './fixtures/auth.js';
import { FUTURE_EXPIRY } from './fixtures/futureExpiry.js';

const UNDERLYING    = 'NIFTY';
const SYMBOL        = 'NIFTY26DEC25000CE';
const DERIV_URL     = `/admin/derivatives?u=${UNDERLYING}`;
const ACCOUNT       = 'ZG0790';
const PREV_CLOSE    = 24900;

function _realRow() {
  return {
    tradingsymbol: SYMBOL, symbol: SYMBOL, exchange: 'NFO',
    quantity: 50, opening_quantity: 50, overnight_quantity: 50,
    day_buy_quantity: 0, day_sell_quantity: 0, day_sell_value: 0,
    average_price: 200.0, last_price: 210.0, close_price: 195.0,
    pnl: 500.0, day_change_val: 50.0, unrealised_pnl: 500.0, realised_pnl: 0,
    account: ACCOUNT, source: 'live',
  };
}

function _armCommonRoutes(page, state) {
  return Promise.all([
    page.route('**/api/positions**', (route) => {
      route.fulfill({
        status: 200, contentType: 'application/json',
        body: JSON.stringify({ rows: [_realRow()], summary: [], refreshed_at: new Date().toISOString(), source: 'snapshot', as_of: null }),
      });
    }),
    page.route('**/api/instruments**', (route) => {
      route.fulfill({
        status: 200, contentType: 'application/json',
        body: JSON.stringify({
          cycle_date: '2026-09-29', count: 1,
          items: [{ s: SYMBOL, e: 'NFO', t: 'CE', ls: 50, ts: 0.05, u: UNDERLYING, x: FUTURE_EXPIRY, k: 25000 }],
        }),
      });
    }),
    page.route('**/api/holdings**', (route) => {
      route.fulfill({ status: 200, contentType: 'application/json', body: JSON.stringify({ rows: [], summary: [], refreshed_at: new Date().toISOString(), source: 'snapshot', as_of: null }) });
    }),
    page.route('**/api/watchlist**', (route) => {
      route.fulfill({ status: 200, contentType: 'application/json', body: JSON.stringify({ watchlists: [], symbols: [] }) });
    }),
    // Same SSE-mock idiom as options_payoff_chg_flash_direction.spec.js /
    // derivatives_payoff_overlay_flash.spec.js — the chart's `spot`/
    // `spotPct` props are driven by the underlying's own live tick.
    page.route('**/api/quotes/stream', async (route) => {
      if (state.tickLtp == null) {
        route.fulfill({ status: 200, contentType: 'text/event-stream', body: 'event: heartbeat\ndata: {}\n\n' });
        return;
      }
      const frame = `event: tick\ndata: ${JSON.stringify({ sym: 'NIFTY 50', ltp: state.tickLtp })}\n\n`;
      route.fulfill({ status: 200, contentType: 'text/event-stream', body: frame });
    }),
  ]);
}

function _strategyAnalyticsBody(body, spot) {
  const _greeks = { delta: 0.5, gamma: 0.01, theta: -0.3, vega: 0.2, rho: 0.01 };
  return JSON.stringify({
    underlying: UNDERLYING, spot, spot_prev_close: PREV_CLOSE,
    legs: (body?.legs ?? []).map(l => ({ ...l, greeks: _greeks })),
    payoff: [
      { spot: spot - 1000, today_value: -100, expiry_value: -100 },
      { spot, today_value: 500, expiry_value: 500 },
      { spot: spot + 1000, today_value: 900, expiry_value: 900 },
    ],
    risk: { breakevens: [24800] }, breakevens: [24800],
    pnl_at_spot: 500, exp_pnl_at_spot: 500,
    dte: 15, iv: 0.18, aggregate_greeks: _greeks,
  });
}

test.describe('Derivatives — Payoff LTP and Chg% never desync (one frozen while the other keeps moving)', () => {
  test('across a sequence of live ticks, every Chg% change is accompanied by an LTP change', async ({ page }) => {
    test.setTimeout(180_000);
    await loginAsAdmin(page);

    const state = { spot: 25100, calls: 0, tickLtp: null };
    await _armCommonRoutes(page, state);
    // The underlying's REST spot would otherwise be the live dev quote and
    // race the mocked SSE ticks; answer it from the same tick state.
    // The underlying's REST quote (POST /api/quote/batch, the Legs-grid anchor
    // and the Payoff spot) would otherwise be the live dev quote and race the
    // mocked SSE ticks; answer it from the same tick state.
    await page.route('**/api/quote/batch', async (route) => {
      let keys = [];
      try { keys = JSON.parse(route.request().postData() || '{}').keys || []; } catch { /* ignore */ }
      const ltp = state.tickLtp ?? state.spot;
      const items = keys.map((k) => {
        const [exchange, tradingsymbol] = String(k).split(':');
        return { exchange, tradingsymbol, ltp, close: PREV_CLOSE };
      });
      route.fulfill({ status: 200, contentType: 'application/json', body: JSON.stringify({ items }) });
    });
    await page.route('**/api/options/strategy-analytics**', async (route) => {
      state.calls++;
      const body = route.request().postDataJSON();
      route.fulfill({ status: 200, contentType: 'application/json', body: _strategyAnalyticsBody(body, state.spot) });
    });

    await page.goto(DERIV_URL, { waitUntil: 'domcontentloaded' });
    const legsGrid = page.locator('.cand-grid');
    await expect(legsGrid).toBeVisible({ timeout: 15_000 });
    await expect.poll(() => state.calls, { timeout: 15_000 }).toBeGreaterThan(0);

    const spotChip = page.locator('.payoff-stats .ps-row', { hasText: 'LTP' }).locator('.ps-v').first();
    const chgChip  = page.locator('.payoff-stats .ps-row', { hasText: 'Chg %' }).locator('.ps-v').first();
    await expect(spotChip).toBeVisible({ timeout: 5_000 });
    await expect(chgChip).toBeVisible({ timeout: 5_000 });

    // A sequence of distinct ticks, deliberately not monotonic (up, down,
    // up, down...) so the Chg% readout is forced to move back and forth
    // too, not just drift in one direction. Fewer, more widely-spaced
    // ticks than the flash-direction sibling spec, since each one needs
    // its own EventSource reconnect (the mocked route fulfills once and
    // terminates, same documented timing class as that spec).
    const ticks = [25150, 25050, 25300];

    let prevLtpText = await spotChip.textContent();
    const samples = [{ ltp: prevLtpText, chg: await chgChip.textContent() }];

    for (const ltp of ticks) {
      state.tickLtp = ltp;
      // Wait for genuine forward progress (the LTP readout actually
      // changed from the previous sample) rather than asserting an exact
      // formatted string — avoids coupling this test to a specific
      // number-formatting convention, and tolerates the documented SSE
      // mock reconnect-timing flakiness other Payoff specs in this
      // directory call out.
      await expect.poll(async () => await spotChip.textContent(), { timeout: 45_000 })
        .not.toBe(prevLtpText);
      const [ltpText, chgText] = await Promise.all([spotChip.textContent(), chgChip.textContent()]);
      samples.push({ ltp: ltpText, chg: chgText });
      prevLtpText = ltpText;
    }

    // The core invariant: a Chg% change is NEVER observed without an
    // accompanying LTP change between the same two samples. (The reverse
    // — LTP moving with Chg% unchanged — is fine; a small move can round
    // to the same displayed percentage.)
    let anyChgChange = false;
    for (let i = 1; i < samples.length; i++) {
      if (samples[i].chg !== samples[i - 1].chg) {
        anyChgChange = true;
        expect(
          samples[i].ltp,
          `Chg% changed from "${samples[i - 1].chg}" to "${samples[i].chg}" between samples ${i - 1}` +
          ` and ${i}, but LTP stayed "${samples[i].ltp}" — this is the exact` +
          ' "LTP frozen while Chg% keeps moving" regression this test guards against.'
        ).not.toBe(samples[i - 1].ltp);
      }
    }
    expect(anyChgChange, 'test setup sanity check: at least one Chg% change must be observed across this tick sequence, or the invariant above is vacuous').toBe(true);
  });
});
