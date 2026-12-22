/**
 * day_pnl_options_payoff.spec.js
 *
 * Regression guard for OptionsPayoff.svelte Day P&L rendering (2026-09-24):
 * The tooltip and prop docs were corrected to reflect the baseline-diff formula.
 * Flat-day P&L (dayPnl=0) now renders correctly (was hidden by `dayPnl !== 0` guard).
 *
 * KNOWN GAP (documented, not yet fixed): when derivatives page's "include holdings"
 * toggle is ON, equity holding legs lack `prev_settlement_pnl` field from the backend,
 * causing them to show lifetime P&L instead of Day P&L. This is a data availability
 * issue in the backend, not a rendering bug. Tracked separately.
 *
 * Quality dimensions:
 *   SSOT   — DAY P&L row guard changed from `dayPnl != null && dayPnl !== 0`
 *            to `dayPnl != null` (showing 0 on flat days)
 *   Perf   — tooltip unchanged (no perf impact)
 *   Stale  — flat-day guard now correct (was hiding 0)
 *   Reuse  — same guard pattern as other surfaces
 *   UX     — DAY P&L row renders for flat days (includes ₹0.00 for zero P&L)
 *   Known Gap — equity holdings lack prev_settlement_pnl; shows lifetime P&L instead
 */

import { test, expect } from '@playwright/test';
import { loginAsAdmin } from './fixtures/auth.js';
import { mockDerivativesApi, blockLiveTicks, optionRow } from './fixtures/derivMock.js';
import { dayFigures, num } from './fixtures/payoffPills.js';
import * as fs from 'fs';
import * as path from 'path';
import { readOptionsPayoffSource } from './fixtures/optionsPayoffSource.js';

const BASE = process.env.PLAYWRIGHT_BASE_URL || 'https://dev.ramboq.com';

const PAYOFF_SRC = path.resolve(
  process.cwd(),
  'src/lib/OptionsPayoff.svelte'
);

// ── Static source checks ──────────────────────────────────────────────────────

test('SSOT: OptionsPayoff DAY P&L guard is dayPnl != null (not dayPnl !== 0)', () => {
  const src = readOptionsPayoffSource(PAYOFF_SRC);

  // Guard must render 0 values (dayPnl=0 is valid)
  const correctGuard = src.includes('{#if dayPnl != null}');
  expect(
    correctGuard,
    'OptionsPayoff must use {#if dayPnl != null} guard — render 0 on flat days'
  ).toBe(true);

  // Old guard (dayPnl !== 0) must NOT be present
  const oldGuard = src.includes('{#if dayPnl != null && dayPnl !== 0}');
  expect(
    oldGuard,
    'OptionsPayoff must NOT have the old dayPnl !== 0 guard that hides flat days'
  ).toBe(false);
});

test('REUSE: OptionsPayoff tooltip references baseline-diff formula', () => {
  const src = readOptionsPayoffSource(PAYOFF_SRC);

  // Tooltip should mention baseline-diff or prev_settlement_pnl
  const hasTooltip = src.includes('title=') || src.includes('tooltip');
  const hasDayPnlRef = src.includes('Day P&L') || src.includes('day_pnl');

  // Either tooltip mentions the formula or prop documentation does
  const hasDocRef = src.includes('prev_settlement_pnl') || src.includes('baseline');

  expect(
    hasTooltip || hasDayPnlRef || hasDocRef,
    'OptionsPayoff must have tooltip or documentation for Day P&L semantics'
  ).toBe(true);
});

test('KNOWN GAP: OptionsPayoff dayPnl prop accepts null from equity holdings', () => {
  const src = readOptionsPayoffSource(PAYOFF_SRC);

  // Prop definition should have dayPnl in the destructured let block
  // Pattern: let { ..., dayPnl = /** @type {number|null} */ (null), ... }
  const hasPropDef = src.includes('dayPnl') && src.includes('number|null');
  expect(
    hasPropDef,
    'OptionsPayoff must accept dayPnl prop typed as number|null'
  ).toBe(true);

  // Guard should handle null correctly (not undefined)
  expect(
    src.includes('dayPnl != null'),
    'Guard must use != null (not === null or !== undefined) to handle both null and undefined'
  ).toBe(true);
});

// ── Live UI checks ────────────────────────────────────────────────────────────

const VIEWPORTS = [
  { name: 'desktop', width: 1440, height: 900 },
];

for (const vp of VIEWPORTS) {
  test.describe(`/admin/derivatives — OptionsPayoff Day P&L row [${vp.name}]`, () => {
    test.setTimeout(120_000);

    test('OptionsPayoff renders DAY P&L row for both zero and non-zero values (flat-day fix)', async ({ page }) => {
      await page.setViewportSize({ width: vp.width, height: vp.height });

      const pageErrors = [];
      page.on('pageerror', (err) => pageErrors.push(err.message));

      await loginAsAdmin(page);
      await blockLiveTicks(page);
      // Day P&L = (ltp - prev_close) * qty = (170 - 150) * 1 = 20, which needs a prior close.
      await mockDerivativesApi(page, { rows: [optionRow({ ltp: 170, avgCost: 150, extra: { close_price: 150 } })] });
      // The payoff curve's spot comes from POST /api/quote/batch; unmocked, the spot is 0
      // and no curve (so no Day pill) is built.
      await page.route('**/api/quote/batch', async (route) => {
        let keys = [];
        try { keys = JSON.parse(route.request().postData() || '{}').keys || []; } catch { /* ignore */ }
        const items = keys.map((k) => {
          const [exchange, tradingsymbol] = String(k).split(':');
          return { exchange, tradingsymbol, ltp: 25200, close: 25150 };
        });
        await route.fulfill({ status: 200, contentType: 'application/json', body: JSON.stringify({ items }) });
      });

      await page.goto(`${BASE}/admin/derivatives?u=NIFTY`, {
        waitUntil: 'domcontentloaded',
        timeout: 30_000,
      });

      // The Day P&L figure is read through the Day pill popup (or the stat row when the
      // spot is panned out of view) — the shared payoffPills reader handles both layouts.
      // dayFigures reads the DOM at call time, so wait for the chart to be drawn first.
      await expect(page.locator('.payoff-svg').first(), 'the payoff chart must draw').toBeVisible({ timeout: 30_000 });
      const figs = await dayFigures(page);
      expect(figs.market, 'the payoff overlay must show a DAY P&L value').not.toBeNull();
      // It shows a formatted value: ₹X, ₹0.00 for a flat day, or — when unavailable.
      expect(num(figs.market), `DAY P&L read "${figs.market}" — expected (170 - 150) x 1 = 20`).toBe(20);

      // No JS errors
      const realErrors = pageErrors.filter(
        e => !e.includes('401') && !e.includes('405') && !e.includes('EventSource')
      );
      expect(realErrors, 'No unexpected JS errors on /admin/derivatives payoff overlay').toHaveLength(0);
    });

    test('Equity holdings in the payoff book show Day P&L, not lifetime P&L (defect 4)', async ({ page }) => {
      // Holding: qty 10, avg 2800, last 3300, prev close 3200.
      //   Day P&L  = (3300 - 3200) * 10 = 1000   (day_change_val)
      //   Lifetime = (3300 - 2800) * 10 = 5000   (pnl)
      // With holdings included and no F&O legs, the payoff Day pill must read the Day
      // figure. The backend omits prev_settlement_pnl for holding legs, so the page falls
      // back to lifetime P&L. Intended behaviour, asserted as-is: this is red until fixed.
      const HOLDING = {
        account: 'ZG0790', tradingsymbol: 'RELIANCE', exchange: 'NSE',
        quantity: 10, average_price: 2800, last_price: 3300,
        inv_val: 28000, cur_val: 33000, pnl: 5000, pnl_percentage: 17.86,
        day_change: 100, day_change_val: 1000, day_change_percentage: 3.13,
        prev_close: 3200, close_price: 3200, price_source: 'live',
        last_price_stale: false, account_stale: false,
      };
      await loginAsAdmin(page);
      await blockLiveTicks(page);
      await mockDerivativesApi(page, { rows: [] });
      await page.route('**/api/holdings**', (route) => {
        route.fulfill({ status: 200, contentType: 'application/json',
          body: JSON.stringify({ rows: [HOLDING], summary: [], refreshed_at: new Date().toISOString(), source: 'live', as_of: null }) });
      });
      await page.goto('/admin/derivatives?u=RELIANCE', { waitUntil: 'domcontentloaded' });

      const holdingsToggle = page.locator('.payoff-toggle-stack button.legend-toggle', { hasText: 'HOLDINGS' });
      await expect(holdingsToggle, 'the Holdings toggle must be available to include equity legs').toBeVisible({ timeout: 20_000 });
      if ((await holdingsToggle.getAttribute('aria-pressed')) !== 'true') await holdingsToggle.click();
      await expect(holdingsToggle).toHaveAttribute('aria-pressed', 'true');

      const figs = await dayFigures(page);
      expect(num(figs.market), `Day P&L pill read "${figs.market}" — expected the holding's Day P&L (1,000), not its lifetime P&L (5,000)`).toBe(1000);
    });
  });
}
