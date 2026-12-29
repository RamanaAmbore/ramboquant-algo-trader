/**
 * derivatives_legs_paired_expclose_dropdown.spec.js
 *
 * 2026-11 — the derivatives Legs card's 2-option Legs/Exp-Close
 * `<AlgoTabs>` strip became a 3-option Legs/Paired/Exp Close
 * `<Select>` dropdown (see docs/reference/frontend-ui.md "Derivatives page: Legs/Paired/Exp
 * Close as a dropdown, new unpaired default"):
 *
 *   - 'legs'   (new default) — unpaired, account-grouped
 *     (`sortRowsByAccountOnly`): root → tier → strike ASC → CE/PE →
 *     symbol.
 *   - 'paired' — today's CE/PE auto-pair-grouped view, relabeled
 *     (`sortRowsByPairGroup`), stable within a pair group — i.e. it
 *     does NOT re-sort members of the same pair group by strike.
 *   - 'expiry' — Exp Close, unchanged.
 *
 * Fixture design (the divergence proof): two NIFTY CE legs, same account,
 * one long at 24000 (sent first, the only one the mocked close plan says to
 * close), one short at 22000.
 *   - 'paired' follows the server plan (issue 179): rows with lots to close
 *     come first, so 24000 then 22000.
 *   - 'legs' sorts by strike ASC: 22000 then 24000, the exact reverse.
 *
 * Five quality dimensions:
 *  1. SSOT   — asserts the real rendered DOM order, driven by the real
 *              `composeDisplayedCandidates`/`sortRowsByAccountOnly`/
 *              `sortRowsByPairGroup` functions — no reimplementation.
 *  2. Perf   — no extra polling; page's normal load + one dropdown
 *              interaction per mode switch.
 *  3. Stale  — regression guard: if the dropdown wiring regresses to
 *              mode 'legs' always calling `sortRowsByPairGroup` (or
 *              vice versa), this fixture's divergence makes the test
 *              fail loudly, not silently pass.
 *  4. Reuse  — reuses the proven `_mockCommonEndpoints` shape from
 *              derivatives_leg_coherence.spec.js (positions/instruments/
 *              holdings/watchlist/strategy-analytics/quotes-stream).
 *  5. UX     — asserts the operator-visible trigger label text and the
 *              Exp Close mode's header-disabled visual cue.
 *
 * Run:
 *   cd frontend && npx playwright test \
 *     e2e/derivatives_legs_paired_expclose_dropdown.spec.js \
 *     --project=chromium-desktop --workers=1
 */

import { test, expect } from '@playwright/test';
import { loginAsAdmin } from './fixtures/auth.js';

test.setTimeout(60_000);

const UNDERLYING = 'NIFTY';
const ACCOUNT = 'ZG0790';
const SYM_HIGH = 'NIFTY26JUN24000CE'; // long, sent FIRST
const SYM_LOW = 'NIFTY26JUN22000CE';  // short, sent SECOND
const FUTURE_EXPIRY = '2026-12-31'; // far future — not an expiry-today edge case
const DERIV_URL = `/admin/derivatives?u=${UNDERLYING}`;

function _positionsBody(rows) {
  return { rows, summary: [], refreshed_at: new Date().toISOString(), source: 'snapshot', as_of: null };
}

function _ceRow(sym, qty, strike) {
  return {
    tradingsymbol: sym, symbol: sym, exchange: 'NFO',
    quantity: qty, opening_quantity: qty, overnight_quantity: qty,
    day_buy_quantity: 0, day_sell_quantity: 0, day_sell_value: 0,
    average_price: 150.0, last_price: 160.0, close_price: 145.0,
    pnl: 750.0, day_change_val: 750.0, unrealised_pnl: 750.0, realised_pnl: 0,
    account: ACCOUNT, source: 'live', strike,
  };
}

async function _mockCommonEndpoints(page, rows) {
  await page.route('**/api/positions**', (route) => {
    route.fulfill({ status: 200, contentType: 'application/json', body: JSON.stringify(_positionsBody(rows)) });
  });

  await page.route('**/api/instruments**', (route) => {
    route.fulfill({
      status: 200, contentType: 'application/json',
      body: JSON.stringify({
        cycle_date: '2026-09-29', count: 2,
        items: [
          { s: SYM_HIGH, e: 'NFO', t: 'CE', ls: 75, ts: 0.05, u: UNDERLYING, x: FUTURE_EXPIRY, k: 24000 },
          { s: SYM_LOW, e: 'NFO', t: 'CE', ls: 75, ts: 0.05, u: UNDERLYING, x: FUTURE_EXPIRY, k: 22000 },
        ],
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

  await page.route('**/api/options/strategy-analytics**', (route) => {
    const body = route.request().postDataJSON();
    const _greeks = { delta: 0.5, gamma: 0.01, theta: -0.3, vega: 0.2, rho: 0.01 };
    route.fulfill({
      status: 200, contentType: 'application/json',
      body: JSON.stringify({
        underlying: UNDERLYING, spot: 23000, spot_prev_close: 22900,
        legs: (body?.legs ?? []).map((l) => ({ ...l, greeks: _greeks })),
        payoff: [
          { spot: 20000, today_value: -500, expiry_value: -500 },
          { spot: 23000, today_value: 750, expiry_value: 750 },
          { spot: 26000, today_value: 2000, expiry_value: 2000 },
        ],
        risk: { breakevens: [22000] }, breakevens: [22000],
        pnl_at_spot: 750, exp_pnl_at_spot: 750,
        dte: 180, iv: 0.18, aggregate_greeks: _greeks,
      }),
    });
  });

  // Plan: only the 24000 leg has lots to close, so Paired (plan order:
  // something to close first) is the reverse of the Legs strike order.
  const planLeg = (symbol, qty, close) => ({ id: symbol, account: 'ZG####', symbol, underlying: UNDERLYING,
    option_type: 'CE', qty, lots: qty / 75, moneyness: close ? 'ITM' : 'OTM', pair_id: null,
    residual_qty: close ? qty : 0, needs_close: close });
  await page.route('**/api/expiry/close-plan**', (route) => {
    route.fulfill({ status: 200, contentType: 'application/json', body: JSON.stringify({ exchanges: [
      { exchange: 'NFO', status: 'ok', note: '', pairs: [],
        legs: [planLeg(SYM_HIGH, 75, true), planLeg(SYM_LOW, -75, false)] }] }) });
  });

  // Quote stream — heartbeat only, no live ticks needed for this test.
  await page.route('**/api/quotes/stream', async (route) => {
    route.fulfill({ status: 200, contentType: 'text/event-stream', body: 'event: heartbeat\ndata: {}\n\n' });
  });
}

/** Returns the Legs grid's data-row symbols, in rendered DOM order. */
async function _rowSymbols(page) {
  const texts = await page.locator('.cand-row:not(.cand-row-total) .cand-sym').allTextContents();
  return texts.map((t) => t.replace(/\s+/g, ' ').trim());
}

test.describe('Derivatives Legs card — Legs/Paired/Exp Close dropdown', () => {
  test('switching the dropdown shows the correct row order/state for each of the 3 modes', async ({ page }) => {
    await loginAsAdmin(page);
    const rows = [_ceRow(SYM_HIGH, 75, 24000), _ceRow(SYM_LOW, -75, 22000)];
    await _mockCommonEndpoints(page, rows);

    await page.goto(DERIV_URL, { waitUntil: 'domcontentloaded', timeout: 30_000 });

    const trigger = page.locator('#opt-legs-view');
    await expect(trigger).toBeVisible({ timeout: 20_000 });

    // Wait for both legs to actually render before asserting order.
    await expect(page.locator('.cand-row:not(.cand-row-total)')).toHaveCount(2, { timeout: 20_000 });

    // Underlying-anchor row (`legsUnderlyingAnchor`, +page.svelte) — its
    // own guard was widened from `legsTab !== 'legs'` to `legsTab ===
    // 'expiry'` as part of this same change (previously a confirmed
    // regression: the old guard would have hidden the anchor on the new
    // 'paired' view, today's actual main/default-looking view). Asserted
    // across all 3 modes below, alongside each mode's own row-order check.
    const anchor = page.locator('.cand-body-rows > .cand-row-underlying-anchor');

    // ── Mode 1: 'legs' (default) — unpaired, strike ASC ────────────────
    await expect(trigger).toHaveText(/^Legs/);
    await expect(anchor, "underlying anchor must render on the 'legs' view").toBeVisible({ timeout: 10_000 });
    const legsOrder = await _rowSymbols(page);
    expect(legsOrder.some((s) => s.includes('22000'))).toBe(true);
    expect(legsOrder.some((s) => s.includes('24000'))).toBe(true);
    const legsIdx22000 = legsOrder.findIndex((s) => s.includes('22000'));
    const legsIdx24000 = legsOrder.findIndex((s) => s.includes('24000'));
    expect(legsIdx22000, "'legs' mode: 22000 strike must sort BEFORE 24000 (strike ASC)")
      .toBeLessThan(legsIdx24000);

    // ── Mode 2: 'paired' — CE/PE auto-paired, preserves original array
    //    order within the shared pair group (24000 sent first) ─────────
    await trigger.click();
    await page.getByRole('option', { name: /^Paired/ }).click();
    await expect(trigger).toHaveText(/^Paired/);
    // Regression guard: the OLD guard (`legsTab !== 'legs'`) would have
    // returned null here, since legsTab is now 'paired', not 'legs'.
    await expect(anchor, "underlying anchor must ALSO render on the 'paired' view (confirmed regression if hidden)")
      .toBeVisible({ timeout: 10_000 });
    const pairedOrder = await _rowSymbols(page);
    const pairedIdx22000 = pairedOrder.findIndex((s) => s.includes('22000'));
    const pairedIdx24000 = pairedOrder.findIndex((s) => s.includes('24000'));
    expect(pairedIdx24000, "'paired' mode: 24000 (sent first) must sort BEFORE 22000 — the exact reverse of 'legs'")
      .toBeLessThan(pairedIdx22000);

    // The two modes must disagree on this fixture — proves 'legs' and
    // 'paired' are genuinely different sort functions, not aliases.
    expect(legsOrder).not.toEqual(pairedOrder);

    // ── Mode 3: 'expiry' (Exp Close) — header sort becomes inert, and
    //    the underlying anchor (a Legs/Paired-only concept — Exp Close
    //    has its own expiry-band grouping) must NOT render ───────────
    await trigger.click();
    await page.getByRole('option', { name: /^Exp Close/ }).click();
    await expect(trigger).toHaveText(/^Exp Close/);
    await expect(anchor, "underlying anchor must NOT render on the 'expiry' (Exp Close) view").toHaveCount(0);
    const symbolHeader = page.locator('.cand-headrow [role="columnheader"]', { hasText: 'Symbol' }).first();
    await expect(symbolHeader).toHaveClass(/cand-hdr-disabled/);

    // ── Switch back to 'legs' — confirms the dropdown round-trips ──────
    await trigger.click();
    await page.getByRole('option', { name: /^Legs/ }).click();
    await expect(trigger).toHaveText(/^Legs/);
    const legsOrderAgain = await _rowSymbols(page);
    expect(legsOrderAgain).toEqual(legsOrder);
    await expect(anchor).toBeVisible({ timeout: 10_000 });

    // Mobile-viewport guard (2026-11, live-measured regression at this
    // project's own 360px mobile-portrait viewport): the dropdown
    // trigger's fixed-ish width must never push `.ch-middle` into
    // horizontal overflow, which would clip the caret — the only visual
    // cue this control is a dropdown, not static text. A no-op on wider
    // viewports (plenty of headroom there).
    const middleOverflow = await page.locator('.opt-legs-card .ch-middle')
      .evaluate((el) => el.scrollWidth - el.clientWidth);
    expect(middleOverflow, '.ch-middle must not overflow horizontally because of the view-picker trigger')
      .toBeLessThanOrEqual(0);
  });

  /**
   * issue 179 — no view has a St column; Paired and Exp Close add the
   * Covered and To close columns, Legs does not.
   */
  test('columns: no St anywhere; Covered / To close on Paired and Exp Close only', async ({ page }) => {
    await loginAsAdmin(page);
    const rows = [_ceRow(SYM_HIGH, 75, 24000), _ceRow(SYM_LOW, -75, 22000)];
    await _mockCommonEndpoints(page, rows);

    await page.goto(DERIV_URL, { waitUntil: 'domcontentloaded', timeout: 30_000 });

    const trigger = page.locator('#opt-legs-view');
    await expect(trigger).toBeVisible({ timeout: 20_000 });
    await expect(page.locator('.cand-row:not(.cand-row-total)')).toHaveCount(2, { timeout: 20_000 });

    const totalRow = page.locator('.cand-row.cand-row-total');
    const grid = page.locator('.cand-grid');
    const toCloseHdr = page.locator('.cand-headrow > span', { hasText: /^To close$/ });
    const trackCount = async () => (await grid.evaluate((el) => getComputedStyle(el).gridTemplateColumns))
      .trim().split(/\s+/).filter(Boolean).length;
    const decisionTracks = (page.viewportSize()?.width ?? 0) >= 1180 ? 3 : 0;

    for (const [name, spans, tracks, planCols] of /** @type {const} */ ([
      [/^Legs/, 26, 23, 0], [/^Paired/, 28, 25, 1], [/^Exp Close/, 28, 25, 1]])) {
      await trigger.click();
      await page.getByRole('option', { name }).click();
      await expect(trigger).toHaveText(name);
      await expect(page.locator('.cand-state-hdr, .cand-state-cell')).toHaveCount(0);
      await expect(toCloseHdr).toHaveCount(planCols);
      await expect(totalRow.locator('> span')).toHaveCount(spans);
      await expect.poll(trackCount).toBe(tracks + decisionTracks);
    }
  });

  /**
   * 2026-12-09 — operator: "show day P&L and P&L after lots or quantity"
   * -> "Positions, I want to see the columns after lots column." The
   * Legs grid is a POSITIONS-type view, so Day P&L/P&L now render
   * immediately after Lots (and before Model/Qty/O-N Qty/Avg/P.Close),
   * mirroring the identical Lots-relocation reorder already shipped on
   * MarketPulse's Pulse Positions grid (pulseColumns.js/MarketPulse.svelte).
   *
   * Asserts BOTH the header row's DOM order (SSOT for the column grid
   * itself) AND a real leg row's rendered cell x-position, so a header-
   * only fix that left CandidateLegRow.svelte's own markup unmoved (which
   * would silently misalign every column to its right) fails loudly.
   */
  test('Day P&L / P&L render immediately after Model (price) on the default Legs view', async ({ page }) => {
    await loginAsAdmin(page);
    const rows = [_ceRow(SYM_HIGH, 75, 24000), _ceRow(SYM_LOW, -75, 22000)];
    await _mockCommonEndpoints(page, rows);

    await page.goto(DERIV_URL, { waitUntil: 'domcontentloaded', timeout: 30_000 });

    const trigger = page.locator('#opt-legs-view');
    await expect(trigger).toBeVisible({ timeout: 20_000 });
    await expect(trigger).toHaveText(/^Legs/);
    await expect(page.locator('.cand-row:not(.cand-row-total)')).toHaveCount(2, { timeout: 20_000 });

    // Header order — direct-child spans of `.cand-headrow` are exactly
    // one per rendered column track (the sort-glyph span is nested
    // INSIDE each header span, not a direct child, so this selector
    // never double-counts). Strip the always-present (possibly hidden
    // via visibility, but still present in textContent) sort glyph
    // before comparing.
    const headerTexts = (await page.locator('.cand-headrow > span').allTextContents())
      .map((t) => t.replace(/[▲▼]+$/, '').replace(/\s+/g, ' ').trim());

    const lotsIdx = headerTexts.indexOf('Lots');
    const dayPnlIdx = headerTexts.indexOf('Day P&L');
    const pnlIdx = headerTexts.indexOf('P&L');
    const modelIdx = headerTexts.indexOf('Model');
    expect(lotsIdx, `Lots header not found in: ${JSON.stringify(headerTexts)}`).toBeGreaterThanOrEqual(0);
    expect(dayPnlIdx, `Day P&L header not found in: ${JSON.stringify(headerTexts)}`).toBeGreaterThanOrEqual(0);
    expect(pnlIdx, `P&L header not found in: ${JSON.stringify(headerTexts)}`).toBeGreaterThanOrEqual(0);
    expect(modelIdx, `Model header not found in: ${JSON.stringify(headerTexts)}`).toBeGreaterThanOrEqual(0);

    expect(dayPnlIdx, 'Day P&L must sit immediately after Model (price)').toBe(modelIdx + 1);
    expect(pnlIdx, 'P&L must sit immediately after Day P&L').toBe(dayPnlIdx + 1);
    expect(lotsIdx, 'Lots (size cluster) must precede Model (price cluster)').toBeLessThan(modelIdx);

    // Real-row alignment — a leg row's own Day P&L/P&L cells (the two
    // `.cand-pnl` cells closest to Lots) must sit at the SAME x-position
    // as the corresponding header cells, proving CandidateLegRow.svelte's
    // markup actually moved in lockstep with the header, not just the
    // header's own text.
    const firstRealRow = page.locator('.cand-row:not(.cand-row-total)').first();
    const [lotsHdrBox, dayPnlHdrBox, pnlHdrBox, modelHdrBox] = await Promise.all([
      page.locator('.cand-headrow > span', { hasText: /^Lots/ }).boundingBox(),
      page.locator('.cand-headrow > span', { hasText: /^Day P&L/ }).boundingBox(),
      page.locator('.cand-headrow > span', { hasText: /^P&L[▲▼]?$/ }).boundingBox(),
      page.locator('.cand-headrow > span', { hasText: /^Model/ }).boundingBox(),
    ]);
    const pnlCells = firstRealRow.locator('.cand-pnl');
    const rowDayPnlBox = await pnlCells.nth(0).boundingBox();
    const rowPnlBox = await pnlCells.nth(1).boundingBox();
    expect(rowDayPnlBox, 'leg row Day P&L cell box').not.toBeNull();
    expect(rowPnlBox, 'leg row P&L cell box').not.toBeNull();

    // Column order left-to-right: Lots < Model < Day P&L < P&L.
    expect(lotsHdrBox.x).toBeLessThan(modelHdrBox.x);
    expect(modelHdrBox.x).toBeLessThan(dayPnlHdrBox.x);
    expect(dayPnlHdrBox.x).toBeLessThan(pnlHdrBox.x);
    // The leg row's own Day P&L/P&L cells land on the same x as the header.
    expect(Math.abs(rowDayPnlBox.x - dayPnlHdrBox.x), `row.x=${rowDayPnlBox.x} header.x=${dayPnlHdrBox.x}`).toBeLessThan(1.5);
    expect(Math.abs(rowPnlBox.x - pnlHdrBox.x), `row.x=${rowPnlBox.x} header.x=${pnlHdrBox.x}`).toBeLessThan(1.5);
  });
});
