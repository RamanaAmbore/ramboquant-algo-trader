/**
 * wave2_payoff_day_model_pnl_chip.spec.js
 *
 * 2026-12 Wave 2 Fix 10(a) — the Payoff chart's `.payoff-stats` overlay
 * gains a new "Day Model P&L" row immediately after the existing
 * "Day P&L" row, fed by `modelDayPnlContribution()` (nav.js) over the
 * SAME enabled-leg basket `candidatesDayPnl` already uses — the
 * identical per-row value NavStrip's "Model P&L" pill and the
 * MarketPulse Positions grid's "Model P&L" column already read.
 *
 * Also exercises Fix 10(b)'s label-order audit result on
 * PerformancePage.svelte: the two renamed "Day P&L" -> "Market P&L"
 * column headers (positions TOTAL grid + positions summary grid), while
 * holdings keeps its own, deliberately different "Day P&L" header.
 *
 * Reuses the mock-endpoint pattern established by
 * `payoff_chart_exp_pnl_pill_marks_and_legend.spec.js` (flat payoff
 * curve, synthetic spot anchor, `/admin/derivatives?u=NIFTY`) — local
 * copies per this suite's established per-file convention.
 *
 * Five quality dimensions:
 *  1. SSOT   — modelDayPnl reads the SAME shared helper NavStrip/
 *              MarketPulse's Model P&L already use, not a fresh
 *              re-derivation
 *  2. Perf   — single mocked page load, no live polling wait
 *  3. Stale  — pins the new row's exact position (right after Day P&L,
 *              not the bottom legend) and the corrected PerformancePage
 *              headers
 *  4. Reuse  — reuses the established mockCommonEndpoints/
 *              gotoNiftyStrategy pattern verbatim
 *  5. UX     — the new row never collides with the pre-existing, unrelated
 *              "Model P&L" stat row further down the SAME overlay
 *
 * Run:
 *   cd frontend && npx playwright test wave2_payoff_day_model_pnl_chip --project=chromium-desktop --workers=1
 */

import { mockMarketStatus } from './fixtures/marketStatus.js';
import { test, expect } from '@playwright/test';
import { readFileSync } from 'fs';
import path from 'path';
import { loginAsAdmin } from './fixtures/auth.js';
import { dayFigures } from './fixtures/payoffPills.js';
import { readOptionsPayoffSource } from './fixtures/optionsPayoffSource.js';

const DIR = import.meta.dirname ?? new URL('.', import.meta.url).pathname;
const PAYOFF_PATH = path.resolve(DIR, '../src/lib/OptionsPayoff.svelte');

const ACCOUNT_A = 'ZG0790';
const OPEN_PNL = 1234;

function positionsBody(rows) {
  return { rows, summary: [], refreshed_at: new Date().toISOString(), source: 'snapshot', as_of: null };
}

function optionRow({ symbol, account, qty, avgCost, ltp, pnl = 0, modelDayPnl }) {
  return {
    ...(modelDayPnl !== undefined ? { model_day_pnl: modelDayPnl } : {}),
    tradingsymbol: symbol, symbol, account,
    quantity: qty, average_price: avgCost, last_price: ltp,
    pnl, realised: 0, unrealised: 0,
    overnight_quantity: qty, day_buy_quantity: 0, day_sell_quantity: 0,
    day_buy_value: 0, day_sell_value: 0,
  };
}

async function blockLiveTicks(page) {
  await mockMarketStatus(page, { nse_open: true, mcx_open: true });
  await page.route('**/api/simulator/status**', (route) => route.fulfill({
    status: 200, contentType: 'application/json', body: JSON.stringify({ active: false }),
  }));
  await page.route('**/api/quotes/stream', (route) => route.abort());
  await page.routeWebSocket('**/ws/performance', (ws) => ws.close());
  await page.routeWebSocket('**/ws/algo', (ws) => ws.close());
}

async function mockCommonEndpoints(page, { positionsRows, instrumentItems, strategyResponse }) {
  await page.route('**/api/positions**', (route) => {
    route.fulfill({ status: 200, contentType: 'application/json', body: JSON.stringify(positionsBody(positionsRows)) });
  });
  await page.route('**/api/instruments**', (route) => {
    route.fulfill({
      status: 200, contentType: 'application/json',
      body: JSON.stringify({ cycle_date: '2026-11-26', count: instrumentItems.length, items: instrumentItems }),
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
  await page.route('**/api/options/strategy-analytics**', (route) => {
    route.fulfill({ status: 200, contentType: 'application/json', body: JSON.stringify(strategyResponse) });
  });
}

function flatCurve(expiryValue, todayValue, spotCenter) {
  const pts = [spotCenter * 0.8, spotCenter, spotCenter * 1.2];
  return pts.map((spot) => ({ spot, today_value: todayValue, expiry_value: expiryValue }));
}

async function gotoNiftyStrategy(page, { expPnl, todayPnl, spot = 20000, openPnl = 0, modelDayPnl }) {
  await loginAsAdmin(page);
  await blockLiveTicks(page);
  await page.clock.setFixedTime(new Date('2026-11-26T10:00:00+05:30'));

  const SYM = 'NIFTY26NOV20000CE';
  await mockCommonEndpoints(page, {
    positionsRows: [optionRow({ symbol: SYM, account: ACCOUNT_A, qty: 1, avgCost: 100, ltp: 110, pnl: openPnl, modelDayPnl })],
    instrumentItems: [
      { s: SYM, e: 'NFO', t: 'CE', ls: 50, ts: 0.05, u: 'NIFTY', x: '2026-11-27', k: spot },
    ],
    strategyResponse: {
      underlying: 'NIFTY', spot, spot_prev_close: spot,
      spot_anchor_contract: 'NIFTY_TEST_SPOT_ANCHOR', spot_source: 'futures',
      legs: [
        { symbol: SYM, qty: 1, strike: spot, opt_type: 'CE', greeks: { delta: 0.5, gamma: 0.01, theta: -0.3, vega: 0.2, rho: 0.01 } },
      ],
      payoff: flatCurve(expPnl, todayPnl, spot),
      risk: { breakevens: [spot] }, breakevens: [spot],
      pnl_at_spot: todayPnl, exp_pnl_at_spot: expPnl,
      dte: 1, iv: 0.3, aggregate_greeks: { delta: 1.0, gamma: 0.02, theta: -0.6, vega: 0.4, rho: 0.02 },
    },
  });

  await page.goto('/admin/derivatives?u=NIFTY', { waitUntil: 'domcontentloaded' });
  const overlay = page.locator('.payoff-stats');
  await expect(overlay).toBeVisible({ timeout: 20_000 });
  const legsChip = overlay;
  await expect(legsChip).not.toHaveAttribute('data-leg-count', '0', { timeout: 15_000 });
  return overlay;
}

test.describe('Payoff chart overlay — "Day Model P&L" row (2026-12 Wave 2 Fix 10(a))', () => {
  test('SOURCE: OptionsPayoff.svelte renders a "Day Model P&L" row immediately after "Day P&L", distinct from the pre-existing "Model P&L" stat row', () => {
    const src = readOptionsPayoffSource(PAYOFF_PATH);

    // 2026-12-20: these rows now render only while the spot is out of view
    // (`_spotOutOfView`); in view the figures are in the Day pill's click popup.
    const dayPnlIdx = src.indexOf("{#if dayPnl != null && _spotOutOfView}");
    expect(dayPnlIdx, '"Day P&L" row block not found').toBeGreaterThan(-1);
    const dayModelIdx = src.indexOf('{#if modelDayPnl != null && _spotOutOfView}', dayPnlIdx);
    expect(dayModelIdx, '"Day Model P&L" row block not found').toBeGreaterThan(-1);
    // The new row must sit between the Day P&L block and the Mark P&L /
    // Model P&L stat-row block further down — never swapped, never
    // merged into the bottom legend.
    const markPnlIdx = src.indexOf("Mark P&amp;L", dayModelIdx);
    expect(markPnlIdx, 'pre-existing "Mark P&L" stat row not found after the new row').toBeGreaterThan(dayModelIdx);

    const block = src.slice(dayModelIdx, markPnlIdx);
    expect(block, 'the new row must use the "Day Mdl P&L" label text').toContain('Day Mdl P&amp;L');
    expect(block, 'must be fed by the modelDayPnl prop, never a fresh local re-derivation').toMatch(/\{fmtMoney\(modelDayPnl\)\}/);
    // The pill popup reads the same prop, formatted by the pill's own signer.
    expect(src).toContain("popRow('Day Model P&L', fmtSignedMoney(modelDayPnl)");

    // Must not collide textually with the existing bottom legend chips
    // (Today / Day / Exp P&L / Breakeven / Spot per the 2026-12-06 CLAUDE.md
    // entry) — this is a TOP-OVERLAY row, not a legend chip.
    const legendIdx = src.indexOf('payoff-legend');
    expect(dayModelIdx, 'the new row must live in the top .payoff-stats overlay, not the bottom legend').toBeLessThan(legendIdx);
  });

  test('SOURCE: modelDayPnl prop is documented as distinct from the pre-existing "Model P&L" chart-valuation stat row', () => {
    const src = readOptionsPayoffSource(PAYOFF_PATH);
    const propIdx = src.indexOf('modelDayPnl = /** @type {number|null} */ (null)');
    expect(propIdx, 'modelDayPnl prop declaration not found').toBeGreaterThan(-1);
    const propBlock = src.slice(Math.max(0, propIdx - 900), propIdx);
    expect(propBlock).toMatch(/Distinct from the "Model P&L"/);
    expect(propBlock).toMatch(/modelDayPnlStrict/);
  });

  test('LIVE: the overlay shows both "Day P&L" and "Day Mdl P&L" rows, in that order, with a real money value', async ({ page }) => {
    test.setTimeout(60_000);
    const overlay = await gotoNiftyStrategy(page, { expPnl: 500, todayPnl: 600, spot: 20000, openPnl: OPEN_PNL, modelDayPnl: 77 });

    // 2026-12-20: both figures are read from the Day pill's click popup (the stat rows
    // are now only the pan fallback). Order: Market Day P&L, then Day Model P&L.
    await page.locator('[data-testid="payoff-day-pill-hit"]').click();
    const pop = page.locator('[role="tooltip"]').filter({ has: page.locator('[data-testid="pp-day-market"]') });
    await expect(pop).toBeVisible({ timeout: 15_000 });
    const keys = (await pop.locator('.pp-k').allTextContents()).map((t) => t.trim());
    expect(keys, 'Day popup must list Market Day P&L then Day Model P&L').toEqual(['Market Day P&L', 'Day Model P&L']);
    await page.keyboard.press('Escape');

    const { market: dayText, model: dayModelText } = await dayFigures(page);
    expect(dayModelText, `Day Model P&L must show a real money value, got "${dayModelText}"`).toMatch(/[\d₹]/);
    expect(dayModelText).not.toBe('—');
    // Distinct from Day P&L: the real model value (77), never a copy of the actual Day P&L.
    expect(dayModelText).toMatch(/77/);
    expect(dayModelText).not.toBe(dayText);
  });

  test('LIVE: a leg with no backend model_day_pnl hides "Day Mdl P&L" (no fallback to actual Day P&L)', async ({ page }) => {
    test.setTimeout(60_000);
    await gotoNiftyStrategy(page, { expPnl: 500, todayPnl: 600, spot: 20000, openPnl: OPEN_PNL });
    const { market, model } = await dayFigures(page);
    expect(market, 'Day P&L figure must still show').toBeTruthy();
    expect(model, 'no model value -> no Day Model P&L row (no fallback to actual Day P&L)').toBeNull();
    await expect(page.locator('[data-testid="pp-day-model"]')).toHaveCount(0);
  });

  test('SOURCE: lifetime today-curve row is labelled "Model P&L" (operator 2026-12-19, was "Adj P&L") with matching tooltip; the day row stays "Day Mdl P&L"', () => {
    const src = readOptionsPayoffSource(PAYOFF_PATH);
    expect(src).toMatch(/_psHintOpen\.adj = !_psHintOpen\.adj\)\}>Model P&amp;L/);
    expect(src).toContain('panel title="Model P&amp;L"');
    expect(src).not.toContain('>Adj P&amp;L');
    expect(src).toContain("NavStrip's Model P&amp;L pill additionally substitutes actual Day P&amp;L");
    expect(src).not.toContain("NavStrip's Day Model P&amp;L pill");
    // Mark P&L offset: shown pre-adjustment (today_value - realizedPnl); Adj row only when realizedPnl !== 0
    expect(src).toMatch(/\(curveAtSpot\?\.today_value \?\? 0\) - realizedPnl/);
    expect(src).toMatch(/\{#if realizedPnl !== 0\}/);
    // 2026-12-20: the Exp pill popup lists the same figures (single-sourced).
    expect(src).toContain("popRow('Model P&L', fmtPillPart(curveAtSpot?.today_value)");
    expect(src).toContain("popRow('Market P&L', fmtPillPart(_expMarketV)");
  });
});

test.describe('PerformancePage.svelte — "Day P&L" -> "Market P&L" header rename (2026-12 Wave 2 Fix 10(b))', () => {
  const PERF_PATH = path.resolve(DIR, '../src/lib/PerformancePage.svelte');

  test('positionsCols (Breakdown grid) header is "Market P&L", not "Day P&L"', () => {
    const src = readFileSync(PERF_PATH, 'utf8');
    const start = src.indexOf("colId: 'day_change_val'");
    expect(start, 'positions day_change_val column not found').toBeGreaterThan(-1);
    const end = src.indexOf('},', start);
    const block = src.slice(start, end);
    expect(block).toMatch(/headerName:\s*'Market P&L'/);
  });

  test('positionsSummaryCols header is "Market P&L", not "Day P&L"', () => {
    const src = readFileSync(PERF_PATH, 'utf8');
    const summaryStart = src.indexOf('const positionsSummaryCols');
    const summaryEnd = src.indexOf('], \'account\');', summaryStart);
    const block = src.slice(summaryStart, summaryEnd);
    expect(block).toMatch(/field:\s*'day_change_val',\s*headerName:\s*'Market P&L'/);
  });

  test('holdingsCols / holdingsSummaryCols keep "Day P&L" — the deliberate holdings exception is untouched', () => {
    const src = readFileSync(PERF_PATH, 'utf8');
    const holdSummaryStart = src.indexOf('const holdingsSummaryCols');
    const holdSummaryEnd = src.indexOf('], \'account\');', holdSummaryStart);
    const holdSummaryBlock = src.slice(holdSummaryStart, holdSummaryEnd);
    expect(holdSummaryBlock).toMatch(/field:\s*'day_change_val',\s*headerName:\s*'Day P&L'/);

    const holdColsStart = src.indexOf('const holdingsCols');
    const holdColsEnd = src.indexOf('\n  ];', holdColsStart);
    const holdColsBlock = src.slice(holdColsStart, holdColsEnd);
    expect(holdColsBlock).toMatch(/field:\s*'day_change_val',\s*headerName:\s*'Day P&L'/);
  });
});
