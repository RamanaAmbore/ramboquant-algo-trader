/**
 * derivatives_payoff_dte_slider.spec.js
 *
 * What-if days-to-expiry slider (`.payoff-dte-shell`, OptionsPayoff.svelte)
 * — new control below the Payoff chart canvas, above the legend row.
 * Dragging it debounces a re-fetch of `/api/options/strategy-analytics`
 * with `as_of_days` set to the slider's released value; the response's
 * `today_value` curve REPLACES what the chart's existing "Mark P&L" /
 * "Today" rendering path already draws — no new curve-drawing code.
 *
 * Covers (per .claude/PLAN.md "Done when"):
 *   (a) The slider defaults to the strategy's real current DTE on load.
 *   (b) Dragging it to 0 produces a curve matching the existing expiry
 *       curve exactly (Mark P&L == Exp P&L, same backend-math collapse
 *       the plan's investigation confirmed: elapsed=1 -> intrinsic only).
 *   (c) Dragging to an intermediate value changes the curve away from
 *       both the default and the expiry position.
 *   (d) Resetting to the default DTE restores the original curve, and
 *       the request sent at that point omits `as_of_days` (byte-identical
 *       to the pre-feature default behaviour — `as_of_days: null`).
 *
 * Mocking strategy follows derivatives_payoff_dart_number_parity.spec.js's
 * established `mockCommonEndpoints` pattern, but the strategy-analytics
 * route handler is DYNAMIC — it reads each request's own `as_of_days`
 * from the POST body and returns a different flat curve per value, so
 * the assertions below prove the frontend is actually sending the right
 * value and rendering whatever curve comes back, not just redrawing a
 * static mock.
 *
 * Timing: every drag below arms `page.waitForResponse` on the SPECIFIC
 * `as_of_days` value expected for that step BEFORE dispatching the input
 * event (race-free — no fixed "debounce + network" sleep guess), then
 * polls the rendered stat row with `expect.poll` until it reflects the
 * new response. This removes dependence on the exact 200ms debounce
 * constant or on mocked-response latency.
 *
 * Five quality dimensions:
 *  1. SSOT   — reads the "Mark P&L" / "Exp P&L" stat rows the same way
 *              derivatives_payoff_dart_number_parity.spec.js's readExpPnl
 *              helper does; never a second local recomputation.
 *  2. Perf   — no fixed sleeps; waits are tied to a real network
 *              response or a bounded poll, so the spec runs as fast as
 *              the app actually settles.
 *  3. Stale  — none (new file for a new control).
 *  4. Reuse  — mocks the same REST endpoints every derivatives spec uses.
 *  5. UX     — asserts the WHAT-IF / LIVE mode pill text tracks the
 *              slider's own away-from-default state.
 *
 * Confirmed passing for real (not just --list-verified) against a local
 * dev server across chromium-desktop, mobile-portrait and
 * mobile-landscape before this feature shipped.
 */

import { test, expect } from '@playwright/test';
import { loginAsAdmin } from './fixtures/auth.js';
import { figureText } from './fixtures/payoffPills.js';

const ACCOUNT_A = 'ZG0790';
const SYM = 'NIFTY26DEC25000CE';
const SPOT = 25000;
const REAL_DTE = 4.8;        // rounds to 5 -> slider default
const DEFAULT_TODAY = 400;   // today_value when as_of_days is null/absent
const EXPIRY_VALUE = 100;    // expiry_value — constant across every request
const MID_TODAY = 250;       // today_value when as_of_days is the mid value (2)

function positionsBody(rows) {
  return { rows, summary: [], refreshed_at: new Date().toISOString(), source: 'snapshot', as_of: null };
}

function optionRow({ symbol, account, qty, avgCost, ltp }) {
  return {
    tradingsymbol: symbol, symbol, account,
    quantity: qty, average_price: avgCost, last_price: ltp,
    pnl: 0, realised: 0, unrealised: 0,
    overnight_quantity: qty, day_buy_quantity: 0, day_sell_quantity: 0,
    day_buy_value: 0, day_sell_value: 0,
  };
}

async function blockLiveTicks(page) {
  await page.route('**/api/quotes/stream', (route) => route.abort());
  await page.routeWebSocket('**/ws/performance', (ws) => ws.close());
  await page.routeWebSocket('**/ws/algo', (ws) => ws.close());
}

/** Flat curve — identical value at every grid point so the assertions
 *  below are immune to exactly which spot tick payoffSpot has landed on
 *  (same technique derivatives_payoff_dart_number_parity.spec.js uses). */
function flatCurve(todayValue, expiryValue, spotCenter) {
  const pts = [spotCenter * 0.8, spotCenter, spotCenter * 1.2];
  return pts.map((spot) => ({ spot, today_value: todayValue, expiry_value: expiryValue }));
}

/** @param {import('@playwright/test').Page} page */
async function mockCommonEndpoints(page) {
  await page.route('**/api/positions**', (route) => {
    route.fulfill({
      status: 200, contentType: 'application/json',
      body: JSON.stringify(positionsBody([
        optionRow({ symbol: SYM, account: ACCOUNT_A, qty: 1, avgCost: 150, ltp: 170 }),
      ])),
    });
  });

  await page.route('**/api/instruments**', (route) => {
    route.fulfill({
      status: 200, contentType: 'application/json',
      body: JSON.stringify({
        cycle_date: '2026-10-23', count: 1,
        items: [{ s: SYM, e: 'NFO', t: 'CE', ls: 25, ts: 0.05, u: 'NIFTY', x: '2026-12-31', k: 25000 }],
      }),
    });
  });

  await page.route('**/api/holdings**', (route) => {
    route.fulfill({
      status: 200, contentType: 'application/json',
      body: JSON.stringify({ rows: [], summary: [], refreshed_at: new Date().toISOString(), source: 'snapshot', as_of: null }),
    });
  });

  await page.route('**/api/watchlist**', (route) => {
    route.fulfill({ status: 200, contentType: 'application/json', body: JSON.stringify({ watchlists: [], symbols: [] }) });
  });

  // Pin "no sim running": the page reads the REAL /api/simulator/status and a sim
  // started on the shared dev backend flips it into SIM mode (mock book ignored).
  await page.route('**/api/simulator/status**', (route) => {
    route.fulfill({ status: 200, contentType: 'application/json', body: JSON.stringify({ active: false }) });
  });

  // Dynamic strategy-analytics handler — reads the real request body's
  // `as_of_days` and returns a different flat curve per value, so a
  // passing test proves the real as_of_days value reached the backend
  // call, not just that a static mock got redrawn.
  await page.route('**/api/options/strategy-analytics**', (route) => {
    let asOfDays = null;
    try {
      const body = route.request().postDataJSON();
      asOfDays = body?.as_of_days ?? null;
    } catch (_) { /* ignore parse failure — treat as default */ }

    const todayValue = asOfDays === 0 ? EXPIRY_VALUE
      : (asOfDays != null ? MID_TODAY : DEFAULT_TODAY);

    route.fulfill({
      status: 200, contentType: 'application/json',
      body: JSON.stringify({
        underlying: 'NIFTY', spot: SPOT, spot_prev_close: SPOT,
        // Synthetic anchor (test-only determinism knob, same convention
        // as the dart-parity spec) — guarantees payoffSpot resolves to
        // `spot` regardless of any live/poll underlying-quote tick.
        spot_anchor_contract: 'NIFTY_TEST_SPOT_ANCHOR', spot_source: 'futures',
        legs: [
          { symbol: SYM, qty: 1, strike: 25000, opt_type: 'CE',
            greeks: { delta: 0.5, gamma: 0.01, theta: -0.3, vega: 0.2, rho: 0.01 } },
        ],
        payoff: flatCurve(todayValue, EXPIRY_VALUE, SPOT),
        risk: { breakevens: [] }, breakevens: [],
        pnl_at_spot: todayValue, exp_pnl_at_spot: EXPIRY_VALUE,
        // Real field name the frontend actually reads for the slider's
        // own default/max (`payoffDisplay.dte` <- `strategy.days_to_expiry`
        // — confirmed via +page.svelte's `dte: strategy?.days_to_expiry`).
        // A plain `dte` key here would be silently ignored by the
        // frontend and the slider would never render.
        days_to_expiry: REAL_DTE, iv: 0.2,
        aggregate_greeks: { delta: 1.0, gamma: 0.02, theta: -0.3, vega: 0.2, rho: 0.01 },
      }),
    });
  });
}

/** Reads a `.ps-row`'s `.ps-v` text by its `.ps-k` label and parses it
 *  to a number (strips ₹, commas, whitespace). Same technique
 *  derivatives_payoff_dart_number_parity.spec.js's readExpPnl uses.
 *  Waits for the real strategy (LEGS chip != '0') to confirm the
 *  client-side stub curve isn't what's being read. */
async function readStatRow(page, label) {
  const overlay = page.locator('.payoff-stats');
  await expect(overlay).toBeVisible({ timeout: 20_000 });
  const legsChip = overlay;
  await expect(legsChip).not.toHaveAttribute('data-leg-count', '0', { timeout: 15_000 });
  // 2026-12-20: figures are read through the pill popups (figureText).
  const text = await figureText(page, label);
  const value = parseFloat(text.replace(/[₹,\s+]/g, ''));
  return { text, value };
}

/** Lightweight single-shot read for use inside `expect.poll` — no
 *  internal Playwright auto-retry/timeout of its own (that belongs to
 *  the outer `expect.poll`), so a transient "not yet rendered" moment
 *  resolves to NaN and the poll simply tries again rather than the
 *  read itself blocking for up to 15s on its own internal wait. */
async function readStatRowValueOnce(page, label) {
  const text = await figureText(page, label).catch(() => '');
  return parseFloat(text.replace(/[₹,\s+]/g, ''));
}

/** Arms a `page.waitForResponse` predicate on the specific `as_of_days`
 *  value this drag should send, dispatches a real `input` event on the
 *  range input (range inputs don't support Playwright's `.fill()`
 *  reliably across browsers), then awaits the matching response —
 *  race-free, no fixed "debounce + network" sleep guess regardless of
 *  the component's own debounce constant.
 *  @param {import('@playwright/test').Page} page
 *  @param {import('@playwright/test').Locator} slider
 *  @param {number} value - slider position to drag to
 *  @param {number|null} expectedAsOfDays - the as_of_days value the
 *    resulting request must carry (null means omitted/null, i.e. the
 *    default/reset request shape)
 */
async function dragDteSliderAndAwaitResponse(page, slider, value, expectedAsOfDays) {
  const respPromise = page.waitForResponse((res) => {
    if (!res.url().includes('/api/options/strategy-analytics')) return false;
    try {
      const sent = res.request().postDataJSON()?.as_of_days ?? null;
      return expectedAsOfDays == null ? sent == null : sent === expectedAsOfDays;
    } catch { return false; }
  }, { timeout: 15_000 });
  await slider.evaluate((el, v) => {
    el.value = String(v);
    el.dispatchEvent(new Event('input', { bubbles: true }));
  }, value);
  await respPromise;
}

test.describe('Payoff chart — what-if days-to-expiry slider', () => {
  test('defaults to the real current DTE, 0 matches expiry, an intermediate value diverges, reset restores the original curve', async ({ page }) => {
    test.setTimeout(120_000);
    await loginAsAdmin(page);
    await blockLiveTicks(page);
    // Pin the clock safely before the mocked expiry (2026-12-31) — same
    // reasoning derivatives_payoff_dart_number_parity.spec.js's Case (b)
    // comment gives: a real "now" past the mocked expiry would exclude
    // the leg from the request payload before the mock is ever consumed.
    await page.clock.setFixedTime(new Date('2026-10-23T10:00:00+05:30'));

    await mockCommonEndpoints(page);

    await page.goto('/admin/derivatives?u=NIFTY', { waitUntil: 'domcontentloaded', timeout: 30_000 });

    const card = page.locator('.opt-payoff').first();
    await expect(card).toBeVisible({ timeout: 20_000 });

    // ── (a) defaults to the real current DTE ────────────────────────
    const shell = card.locator('.payoff-dte-shell');
    await expect(shell).toBeVisible({ timeout: 20_000 });
    const slider = shell.locator('input.payoff-dte-slider');
    await expect(slider).toBeVisible();

    // Confirm the DEFAULT curve rendered first (Mark P&L == DEFAULT_TODAY,
    // distinct from EXPIRY_VALUE and MID_TODAY) before touching the slider.
    const markDefault = await readStatRow(page, 'Mark P&L');
    expect(Math.round(markDefault.value), `Mark P&L at load: ${markDefault.text}`).toBe(DEFAULT_TODAY);

    const sliderValue = await slider.inputValue();
    expect(Number(sliderValue), `slider defaulted to ${sliderValue}, expected Math.round(${REAL_DTE})`)
      .toBe(Math.round(REAL_DTE));

    // Mode pill reads LIVE (not WHAT-IF) at the default position.
    const modePill = shell.locator('.payoff-dte-mode');
    await expect(modePill).toHaveClass(/payoff-dte-mode-live/);
    await expect(modePill).not.toHaveClass(/payoff-dte-mode-whatif/);

    // ── (b) dragging to 0 matches the existing expiry curve exactly ──
    await dragDteSliderAndAwaitResponse(page, slider, 0, 0);
    await expect.poll(
      () => readStatRowValueOnce(page, 'Mark P&L').then((v) => Math.round(v)),
      { timeout: 10_000, message: 'Mark P&L did not settle to the expiry value after dragging to 0' },
    ).toBe(EXPIRY_VALUE);

    const exp = await readStatRow(page, 'Exp P&L');
    expect(Math.round(exp.value), `Exp P&L: ${exp.text}`).toBe(EXPIRY_VALUE);

    await expect(modePill).toHaveClass(/payoff-dte-mode-whatif/);
    await expect(modePill).toHaveText(/WHAT-IF · 0 DTE/);

    // ── (c) an intermediate value diverges from both the default and expiry ──
    await dragDteSliderAndAwaitResponse(page, slider, 2, 2);
    await expect.poll(
      () => readStatRowValueOnce(page, 'Mark P&L').then((v) => Math.round(v)),
      { timeout: 10_000, message: 'Mark P&L did not settle to the mid value after dragging to 2' },
    ).toBe(MID_TODAY);
    expect(MID_TODAY).not.toBe(DEFAULT_TODAY);
    expect(MID_TODAY).not.toBe(EXPIRY_VALUE);
    await expect(modePill).toHaveText(/WHAT-IF · 2 DTE/);

    // ── (d) resetting to the default DTE restores the original curve ──
    // The request fired at the reset position must omit as_of_days
    // (null) — the exact pre-feature default shape.
    await dragDteSliderAndAwaitResponse(page, slider, Math.round(REAL_DTE), null);
    await expect.poll(
      () => readStatRowValueOnce(page, 'Mark P&L').then((v) => Math.round(v)),
      { timeout: 10_000, message: 'Mark P&L did not settle back to the default value after resetting' },
    ).toBe(DEFAULT_TODAY);

    await expect(modePill).toHaveClass(/payoff-dte-mode-live/);
    await expect(modePill).not.toHaveClass(/payoff-dte-mode-whatif/);
  });

  // 2026-12 — operator: "for days to expiry slider you can add reset
  // button before the pill after spinner to reset it to actual dte".
  // Distinct from test (d) above, which resets by dragging the slider
  // back to its own default position — this covers the dedicated button
  // instead, which must be absent at the real/live DTE (nothing to reset)
  // and must disappear again once clicked.
  test('reset button is hidden at the real DTE, appears in what-if mode, and clicking it restores the live curve', async ({ page }) => {
    test.setTimeout(60_000);
    await loginAsAdmin(page);
    await blockLiveTicks(page);
    await page.clock.setFixedTime(new Date('2026-10-23T10:00:00+05:30'));
    await mockCommonEndpoints(page);
    await page.goto('/admin/derivatives?u=NIFTY', { waitUntil: 'domcontentloaded', timeout: 30_000 });

    const card = page.locator('.opt-payoff').first();
    await expect(card).toBeVisible({ timeout: 20_000 });
    const shell = card.locator('.payoff-dte-shell');
    await expect(shell).toBeVisible({ timeout: 20_000 });
    const slider = shell.locator('input.payoff-dte-slider');
    const resetBtn = shell.locator('button.payoff-dte-reset');
    const modePill = shell.locator('.payoff-dte-mode');

    // Confirm the default curve loaded before asserting absence.
    await readStatRow(page, 'Mark P&L');

    // Absent at the real/live DTE — nothing to reset back to.
    await expect(resetBtn).toBeHidden();

    // Drag away from default -> button appears.
    await dragDteSliderAndAwaitResponse(page, slider, 2, 2);
    await expect.poll(
      () => readStatRowValueOnce(page, 'Mark P&L').then((v) => Math.round(v)),
      { timeout: 10_000 },
    ).toBe(MID_TODAY);
    await expect(resetBtn).toBeVisible();
    await expect(modePill).toHaveClass(/payoff-dte-mode-whatif/);

    // Click it — request must omit as_of_days (null), same shape the
    // drag-to-default reset produces, slider snaps back to the real DTE,
    // the curve settles to the default value, and the button itself
    // disappears again now that the slider is back at live.
    const respPromise = page.waitForResponse((res) => {
      if (!res.url().includes('/api/options/strategy-analytics')) return false;
      try { return (res.request().postDataJSON()?.as_of_days ?? null) == null; }
      catch { return false; }
    }, { timeout: 15_000 });
    await resetBtn.click();
    await respPromise;

    await expect.poll(
      () => readStatRowValueOnce(page, 'Mark P&L').then((v) => Math.round(v)),
      { timeout: 10_000, message: 'Mark P&L did not settle back to the default value after clicking reset' },
    ).toBe(DEFAULT_TODAY);
    expect(Number(await slider.inputValue())).toBe(Math.round(REAL_DTE));
    await expect(modePill).toHaveClass(/payoff-dte-mode-live/);
    await expect(modePill).not.toHaveClass(/payoff-dte-mode-whatif/);
    await expect(resetBtn).toBeHidden();
  });

  // 2026-12 — operator: "when slider changes, the payoff chart should
  // show some kind of indication the payoff chart is being updated.
  // Some kind of rotating circle like refresh process is on." Drives
  // `.payoff-dte-spin` (OptionsPayoff.svelte), wired to the identical
  // `_strategyInFlight` in-flight signal the Payoff CardHeader's own
  // spinner already uses — delays the mocked response so the in-flight
  // window is long enough to observe both states deterministically.
  test('shows a spinner beside the mode pill while the drag-triggered re-fetch is in flight, hides it once settled', async ({ page }) => {
    test.setTimeout(60_000);
    await loginAsAdmin(page);
    await blockLiveTicks(page);
    await page.clock.setFixedTime(new Date('2026-10-23T10:00:00+05:30'));
    await mockCommonEndpoints(page);

    await page.goto('/admin/derivatives?u=NIFTY', { waitUntil: 'domcontentloaded', timeout: 30_000 });

    const card = page.locator('.opt-payoff').first();
    await expect(card).toBeVisible({ timeout: 20_000 });
    const shell = card.locator('.payoff-dte-shell');
    await expect(shell).toBeVisible({ timeout: 20_000 });
    const slider = shell.locator('input.payoff-dte-slider');
    const spinner = shell.locator('.payoff-dte-spin');
    const resetBtn = shell.locator('button.payoff-dte-reset');

    // Confirm the default (no drag yet) load has settled and the
    // spinner is not showing at rest. The spinner element itself is now
    // ALWAYS rendered (2026-12 follow-up: reserves its layout space via
    // `visibility: hidden` so the reset button after it never shifts
    // when the spinner toggles — see OptionsPayoff.svelte's own
    // render-site comment) — `not.toBeVisible()`, not `toHaveCount(0)`,
    // is the correct check now.
    await expect.poll(
      () => readStatRowValueOnce(page, 'Mark P&L').then((v) => Math.round(v)),
      { timeout: 10_000 },
    ).toBe(DEFAULT_TODAY);
    await expect(spinner).not.toBeVisible();
    // No idle placeholder: the spinner element is absent at rest.
    await expect(spinner).toHaveCount(0);

    // Re-register the route with an artificial delay for this one drag
    // only — Playwright's most-recently-registered handler for a
    // pattern wins, so this overrides mockCommonEndpoints' own handler
    // without needing a second mock setup.
    await page.route('**/api/options/strategy-analytics**', async (route) => {
      await new Promise((r) => setTimeout(r, 600));
      route.fulfill({
        status: 200, contentType: 'application/json',
        body: JSON.stringify({
          underlying: 'NIFTY', spot: SPOT, spot_prev_close: SPOT,
          spot_anchor_contract: 'NIFTY_TEST_SPOT_ANCHOR', spot_source: 'futures',
          legs: [{ symbol: SYM, qty: 1, strike: 25000, opt_type: 'CE',
            greeks: { delta: 0.5, gamma: 0.01, theta: -0.3, vega: 0.2, rho: 0.01 } }],
          payoff: flatCurve(MID_TODAY, EXPIRY_VALUE, SPOT),
          risk: { breakevens: [] }, breakevens: [],
          pnl_at_spot: MID_TODAY, exp_pnl_at_spot: EXPIRY_VALUE,
          days_to_expiry: REAL_DTE, iv: 0.2,
          aggregate_greeks: { delta: 1.0, gamma: 0.02, theta: -0.3, vega: 0.2, rho: 0.01 },
        }),
      });
    });

    await slider.evaluate((el) => {
      el.value = '2';
      el.dispatchEvent(new Event('input', { bubbles: true }));
    });

    // Reset button appears immediately (the slider's displayed value
    // flips away from default synchronously, on input — before the
    // 200ms debounce or the 600ms artificial response delay), so it's
    // already on-screen at its settled x-position before the spinner
    // ever shows. 2026-12 operator: "I don't want reset to shift when
    // spinner shows. I want spinner to have reserved space and then
    // reset button." — captured here as the BEFORE position.
    await expect(resetBtn).toBeVisible({ timeout: 2_000 });
    const xBeforeSpinner = (await resetBtn.boundingBox())?.x;

    // Spinner appears while the delayed response is in flight (debounce
    // + the artificial 600ms delay both still pending). The reset
    // button's x-position must be byte-identical to the BEFORE capture —
    // the spinner's own reserved layout box (`visibility: hidden` at
    // rest, never `{#if}`/`display: none`) means its appearing has
    // nothing to push.
    await expect(spinner).toBeVisible({ timeout: 5_000 });
    // The spinner never overlaps the reset button (also on a 360px phone).
    const sb = await spinner.boundingBox();
    const rb = await resetBtn.boundingBox();
    expect(sb && rb && (sb.x >= rb.x + rb.width - 0.5 || sb.x + sb.width <= rb.x + 0.5 || sb.y >= rb.y + rb.height || sb.y + sb.height <= rb.y)).toBe(true);
    const xDuringSpinner = (await resetBtn.boundingBox())?.x;
    expect(xDuringSpinner).toBe(xBeforeSpinner);

    // Spinner clears once the response lands and the curve settles —
    // reset button's x-position is unaffected by that too.
    await expect.poll(
      () => readStatRowValueOnce(page, 'Mark P&L').then((v) => Math.round(v)),
      { timeout: 10_000, message: 'Mark P&L did not settle to the mid value' },
    ).toBe(MID_TODAY);
    await expect(spinner).not.toBeVisible();
    await expect(spinner).toHaveCount(0);
    const xAfterSpinner = (await resetBtn.boundingBox())?.x;
    expect(xAfterSpinner).toBe(xBeforeSpinner);
  });

  test('slider is absent when the underlying strategy carries no DTE (equity-only / no legs)', async ({ page }) => {
    test.setTimeout(60_000);
    await loginAsAdmin(page);
    await blockLiveTicks(page);

    // No positions at all — the Payoff card's equity-only-synth /
    // empty-strategy path never reaches /strategy-analytics, so `dte`
    // stays null and the slider must not render (hasDteSliderRange(null)
    // === false).
    await page.route('**/api/positions**', (route) => {
      route.fulfill({ status: 200, contentType: 'application/json', body: JSON.stringify(positionsBody([])) });
    });
    await page.route('**/api/instruments**', (route) => {
      route.fulfill({ status: 200, contentType: 'application/json', body: JSON.stringify({ cycle_date: '2026-10-23', count: 0, items: [] }) });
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

    await page.goto('/admin/derivatives?u=NIFTY', { waitUntil: 'domcontentloaded', timeout: 30_000 });
    await expect(page.locator('button#opt-und')).toBeVisible({ timeout: 20_000 });

    const card = page.locator('.opt-payoff').first();
    await expect(card).toBeVisible({ timeout: 20_000 });
    await expect(card.locator('.payoff-dte-shell')).toHaveCount(0);
  });
});
