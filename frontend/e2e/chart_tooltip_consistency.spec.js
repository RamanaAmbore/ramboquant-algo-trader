/**
 * chart_tooltip_consistency.spec.js
 *
 * Validates that the hover/click tooltips in ChartWorkspace (/charts) and
 * OptionsPayoff (/admin/derivatives) share the same canonical styling from
 * app.css (.chart-tooltip family).
 *
 * Five quality dimensions:
 *  1. SSOT     — both surfaces use the same .chart-tooltip CSS class; no
 *                divergent background/border/radius/font values at runtime
 *  2. Perf     — tooltip appearance does not introduce a long task > 100ms
 *  3. Stale    — no residual .cw-hover-popup / SVG rect+text tooltip in
 *                ChartWorkspace source; no inline fill attrs on tooltip in
 *                OptionsPayoff source
 *  4. Reusable — both surfaces share app.css class, not per-component CSS
 *  5. UX       — tooltip visible on both desktop and mobile; same computed
 *                background, border, border-radius, and font-family
 *
 * Run:
 *   PLAYWRIGHT_BASE_URL=https://dev.ramboq.com \
 *   npx playwright test e2e/chart_tooltip_consistency.spec.js \
 *   --project=chromium-desktop --project=mobile-portrait --workers=1
 */

import { test, expect } from '@playwright/test';
import { loginAsAdmin } from './fixtures/auth.js';
import * as fs from 'fs';
import * as path from 'path';
import { FUTURE_EXPIRY } from './fixtures/futureExpiry.js';

// Relative URLs: run against the configured baseURL (local vite server) so the
// working-tree code is what is checked; all data comes from route mocks below.
const BASE = '';
const CHARTS_URL      = `${BASE}/charts?symbol=${encodeURIComponent('NIFTY 50')}&mode=live`;
const DERIVATIVES_URL = `${BASE}/admin/derivatives`;

// ── Stale-code checks (Dim 3 + Dim 4) ────────────────────────────────────────

test('Dim 3+4: ChartWorkspace uses .chart-tooltip class, not legacy .cw-hover-popup', () => {
  const cw = fs.readFileSync(
    path.resolve(process.cwd(), 'src/lib/ChartWorkspace.svelte'),
    'utf8',
  );
  const ohlcv = fs.readFileSync(
    path.resolve(process.cwd(), 'src/lib/chart/OhlcvTooltip.svelte'),
    'utf8',
  );
  const tick = fs.readFileSync(
    path.resolve(process.cwd(), 'src/lib/chart/TickTooltip.svelte'),
    'utf8',
  );

  // ChartWorkspace must import and render OhlcvTooltip (delegated tooltip).
  expect(cw).toContain("import OhlcvTooltip from '$lib/chart/OhlcvTooltip.svelte'");
  expect(cw).toContain('<OhlcvTooltip');

  // Legacy class must be gone from both files.
  const combined = cw + ohlcv + tick;
  expect(combined).not.toContain('class="cw-hover-popup"');
  expect(combined).not.toContain('class:cw-hover-popup-pinned');
  expect(combined).not.toContain('class="cw-hp-close"');
  expect(combined).not.toContain('class="cw-hp-ts"');
  expect(combined).not.toContain('class="cw-hp-row"');
  expect(combined).not.toContain('class="cw-hp-label"');
  expect(combined).not.toContain('class="cw-hp-val"');

  // Canonical class must be present in OhlcvTooltip (the delegated child).
  expect(ohlcv).toContain('class="chart-tooltip"');
  expect(ohlcv).toContain('chart-tooltip-pinned');
  expect(ohlcv).toContain('chart-tooltip-ts');
  expect(ohlcv).toContain('chart-tooltip-row');
  expect(ohlcv).toContain('chart-tooltip-label');
  expect(ohlcv).toContain('chart-tooltip-value');
});

test('Dim 3+4: OptionsPayoff uses HTML .chart-tooltip overlay, not SVG rect+text tooltip', () => {
  const src = fs.readFileSync(
    path.resolve(process.cwd(), 'src/lib/OptionsPayoff.svelte'),
    'utf8',
  );
  // Old SVG rect+text tooltip block must be gone — the rect had this specific
  // dark background fill combined with the cyan tooltip border
  expect(src).not.toMatch(/fill="#0f172a"[\s\S]{0,40}stroke="rgba\(125,211,252,0\.30\)"/);
  // Old SVG text labels with amber fill specifically for SPOT/TDAY/EXP rows
  // had font-size="11" on a text element with letter-spacing attr — distinct
  // from the fg-layer dart circles which have no letter-spacing
  expect(src).not.toMatch(/<text[^>]*font-size="11"[^>]*letter-spacing/);
  // Canonical HTML class must be present in a div
  expect(src).toContain('class="chart-tooltip');
  expect(src).toContain('chart-tooltip-label');
  expect(src).toContain('chart-tooltip-value');
});

test('Dim 4: app.css defines the .chart-tooltip canonical class', () => {
  const src = fs.readFileSync(
    path.resolve(process.cwd(), 'src/app.css'),
    'utf8',
  );
  expect(src).toContain('.chart-tooltip {');
  expect(src).toContain('.chart-tooltip-pinned {');
  expect(src).toContain('.chart-tooltip-ts {');
  expect(src).toContain('.chart-tooltip-row {');
  expect(src).toContain('.chart-tooltip-label {');
  expect(src).toContain('.chart-tooltip-value {');
  expect(src).toContain('.chart-tooltip-value.up');
  expect(src).toContain('.chart-tooltip-value.down');
  expect(src).toContain('.chart-tooltip-close {');
  // Canonical values
  expect(src).toContain('rgba(15, 25, 45, 0.95)');       // background
  expect(src).toContain('rgba(125, 211, 252, 0.45)');     // border
  expect(src).toContain('var(--font-numeric)');            // font-family
  expect(src).toContain('var(--c-long)');                  // up color
  expect(src).toContain('var(--c-short)');                 // down color
});

// ── Deterministic mocks ──────────────────────────────────────────────────────
// Real chart/payoff data depends on market state and live positions; the
// tooltip only appears when a chart actually has data, so mock the API shapes.

function fakeBars() {
  const bars = [];
  const today = new Date();
  for (let i = 30; i >= 1; i--) {
    const d = new Date(today.getTime() - i * 86400000);
    bars.push({
      ts: d.toISOString().slice(0, 10),
      open: 100 + i * 0.5, high: 102 + i * 0.5, low: 99 + i * 0.5, close: 101 + i * 0.5,
      volume: 100_000 + i * 1000,
    });
  }
  return bars;
}

async function blockLiveTicks(page) {
  await page.route('**/api/quotes/stream', (route) => route.abort());
  await page.routeWebSocket('**/ws/performance', (ws) => ws.close());
  await page.routeWebSocket('**/ws/algo', (ws) => ws.close());
}

async function mockChartApis(page) {
  await blockLiveTicks(page);
  await page.route('**/api/options/historical**', (route) => route.fulfill({
    status: 200, contentType: 'application/json',
    body: JSON.stringify({ symbol: 'NIFTY 50', instrument_token: 1234, interval: 'day', bars: fakeBars(), partial: false }),
  }));
}

async function mockPayoffApis(page) {
  await blockLiveTicks(page);
  const SYM = 'NIFTY26DEC20000CE';
  const spot = 20000;
  const row = {
    tradingsymbol: SYM, symbol: SYM, account: 'ZG0790', quantity: 1, average_price: 100, last_price: 110,
    pnl: 10, realised: 0, unrealised: 0, overnight_quantity: 1, day_buy_quantity: 0, day_sell_quantity: 0,
    day_buy_value: 0, day_sell_value: 0,
  };
  const empty = { rows: [], summary: [], refreshed_at: new Date().toISOString(), source: 'snapshot', as_of: null };
  await page.route('**/api/positions**', (route) => route.fulfill({
    status: 200, contentType: 'application/json',
    body: JSON.stringify({ ...empty, rows: [row] }),
  }));
  await page.route('**/api/holdings**', (route) => route.fulfill({ status: 200, contentType: 'application/json', body: JSON.stringify(empty) }));
  await page.route('**/api/watchlist**', (route) => route.fulfill({ status: 200, contentType: 'application/json', body: JSON.stringify({ watchlists: [], symbols: [] }) }));
  const items = [{ s: SYM, e: 'NFO', t: 'CE', ls: 50, ts: 0.05, u: 'NIFTY', x: FUTURE_EXPIRY, k: spot }];
  await page.route('**/api/instruments**', (route) => route.fulfill({
    status: 200, contentType: 'application/json',
    body: JSON.stringify({ cycle_date: '2026-12-15', count: items.length, items }),
  }));
  const pts = [0.8, 0.9, 1.0, 1.1, 1.2].map((m, i) => ({ spot: spot * m, today_value: -500 + i * 400, expiry_value: -1000 + i * 600 }));
  await page.route('**/api/options/strategy-analytics**', (route) => route.fulfill({
    status: 200, contentType: 'application/json',
    body: JSON.stringify({
      underlying: 'NIFTY', spot, spot_prev_close: spot,
      spot_anchor_contract: 'NIFTY_TEST_SPOT_ANCHOR', spot_source: 'futures',
      legs: [{ symbol: SYM, qty: 1, strike: spot, opt_type: 'CE', greeks: { delta: 0.5, gamma: 0.01, theta: -0.3, vega: 0.2, rho: 0.01 } }],
      payoff: pts, risk: { breakevens: [spot] }, breakevens: [spot],
      pnl_at_spot: 0, exp_pnl_at_spot: -400, dte: 16, iv: 0.3,
      aggregate_greeks: { delta: 1.0, gamma: 0.02, theta: -0.6, vega: 0.4, rho: 0.02 },
    }),
  }));
}

// ── Runtime style checks (Dim 1 + Dim 5) ─────────────────────────────────────

test.describe('runtime tooltip computed styles', () => {
  test.beforeEach(async ({ page }) => {
    await loginAsAdmin(page);
  });

  /** Hover the centre of an SVG and return the visible .chart-tooltip's computed styles. */
  async function hoverTooltipStyles(page, svgSel) {
    const svg = page.locator(svgSel).first();
    await svg.waitFor({ state: 'visible', timeout: 20000 });
    // Landscape: the plot starts below the fold (#155).
    await svg.evaluate((el) => el.scrollIntoView({ block: 'center' }));
    const box = await svg.boundingBox();
    expect(box, `${svgSel} must have a bounding box`).not.toBeNull();
    const tooltip = page.locator('.chart-tooltip').first();
    // Sweep a few points: the tooltip needs the pointer over a data region.
    for (const fx of [0.5, 0.45, 0.55, 0.4, 0.6]) {
      await page.mouse.move(box.x + box.width * fx, box.y + box.height / 2);
      await page.waitForTimeout(200);
      if (await tooltip.isVisible().catch(() => false)) break;
    }
    await expect(tooltip, `.chart-tooltip must appear when hovering ${svgSel}`).toBeVisible({ timeout: 5000 });
    return await tooltip.evaluate((el) => {
      const s = getComputedStyle(el);
      return {
        backgroundColor: s.backgroundColor,
        borderColor:     s.borderColor,
        borderRadius:    s.borderRadius,
        fontFamily:      s.fontFamily,
      };
    });
  }

  async function getChartTooltipStyles(page) {
    await mockChartApis(page);
    await page.goto(CHARTS_URL, { waitUntil: 'domcontentloaded' });
    return hoverTooltipStyles(page, '.cw-svg');
  }

  async function getPayoffTooltipStyles(page) {
    await mockPayoffApis(page);
    await page.goto(`${DERIVATIVES_URL}?u=NIFTY`, { waitUntil: 'domcontentloaded' });
    return hoverTooltipStyles(page, '.payoff-svg');
  }

  test('Dim 1+5: chart tooltip computed styles match canonical', async ({ page }) => {
    const styles = await getChartTooltipStyles(page);
    // Background: rgba(15, 25, 45, 0.95)
    expect(styles.backgroundColor).toMatch(/rgba?\(15,\s*25,\s*45/);
    // Border-radius: 4px
    expect(styles.borderRadius).toBe('4px');
    // Font-family must include a monospace stack
    expect(styles.fontFamily.toLowerCase()).toMatch(/mono|consolas|menlo|sfmono/);
  });

  test('Dim 1+5: payoff tooltip computed styles match canonical', async ({ page }) => {
    const styles = await getPayoffTooltipStyles(page);
    expect(styles.backgroundColor).toMatch(/rgba?\(15,\s*25,\s*45/);
    expect(styles.borderRadius).toBe('4px');
    expect(styles.fontFamily.toLowerCase()).toMatch(/mono|consolas|menlo|sfmono/);
  });

  test('Dim 1+5: chart and payoff tooltip styles are equal', async ({ browser }) => {
    const ctx1 = await browser.newContext();
    const ctx2 = await browser.newContext();
    const p1   = await ctx1.newPage();
    const p2   = await ctx2.newPage();
    await loginAsAdmin(p1);
    await loginAsAdmin(p2);

    const [chartStyles, payoffStyles] = await Promise.all([
      getChartTooltipStyles(p1),
      getPayoffTooltipStyles(p2),
    ]);
    await ctx1.close();
    await ctx2.close();

    expect(chartStyles.backgroundColor).toBe(payoffStyles.backgroundColor);
    expect(chartStyles.borderRadius).toBe(payoffStyles.borderRadius);
    expect(chartStyles.fontFamily).toBe(payoffStyles.fontFamily);
  });

  test('Dim 2: tooltip appearance does not cause a long task > 100ms', async ({ page }) => {
    await mockChartApis(page);
    await page.goto(CHARTS_URL, { waitUntil: 'domcontentloaded' });

    const svg = page.locator('.cw-svg').first();
    await svg.waitFor({ state: 'visible', timeout: 20000 });

    // Observe long tasks during hover
    await page.evaluate(() => {
      // @ts-ignore
      window._longTaskDurations = [];
      const obs = new PerformanceObserver((list) => {
        for (const entry of list.getEntries()) {
          // @ts-ignore
          window._longTaskDurations.push(entry.duration);
        }
      });
      obs.observe({ type: 'longtask', buffered: false });
      // @ts-ignore
      window._longTaskObs = obs;
    });

    const box = await svg.boundingBox();
    expect(box).not.toBeNull();
    // Sweep across the chart to trigger multiple hover events
    for (let i = 0; i < 5; i++) {
      await page.mouse.move(box.x + (box.width / 6) * (i + 1), box.y + box.height / 2);
      await page.waitForTimeout(60);
    }
    await expect(page.locator('.chart-tooltip').first()).toBeVisible({ timeout: 5000 });

    const maxDuration = await page.evaluate(() => {
      // @ts-ignore
      const durations = window._longTaskDurations ?? [];
      return durations.length ? Math.max(...durations) : 0;
    });

    expect(maxDuration).toBeLessThan(100);
  });

  test('Dim 5 mobile: payoff tooltip visible and fits in viewport on mobile', async ({ page }) => {
    await page.setViewportSize({ width: 390, height: 844 });
    await mockPayoffApis(page);
    await page.goto(`${DERIVATIVES_URL}?u=NIFTY`, { waitUntil: 'domcontentloaded' });

    const svg = page.locator('.payoff-svg').first();
    await svg.waitFor({ state: 'visible', timeout: 20000 });
    await svg.scrollIntoViewIfNeeded();

    const box = await svg.boundingBox();
    expect(box).not.toBeNull();
    const tooltip = page.locator('.chart-tooltip').first();
    for (const fx of [0.5, 0.45, 0.55, 0.4, 0.6]) {
      await page.mouse.move(box.x + box.width * fx, box.y + box.height / 2);
      await page.waitForTimeout(250);
      if (await tooltip.isVisible().catch(() => false)) break;
    }
    await expect(tooltip).toBeVisible({ timeout: 5000 });
    const tooltipBox = await tooltip.boundingBox();
    expect(tooltipBox).not.toBeNull();
    // Tooltip must be within viewport width
    expect(tooltipBox.x).toBeGreaterThanOrEqual(0);
    expect(tooltipBox.x + tooltipBox.width).toBeLessThanOrEqual(400);
  });
});
