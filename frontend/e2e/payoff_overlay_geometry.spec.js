/**
 * Payoff chart overlays stay off the data (issue 165): the stat box sits right
 * of the y-axis labels, and the spot pill sits above the plot, so it cannot
 * cover the expiry curve's peak when spot is at the maximum.
 * A chart 500px wide or less shows the stats as a strip above itself (issue 214),
 * and the Credit/Cost label stays clear of the buttons, pills and curve (issue 215).
 */
import { test, expect } from '@playwright/test';
import { loginAsAdmin } from './fixtures/auth.js';
import { mockMarketStatus } from './fixtures/marketStatus.js';
import { mockDerivativesApi, optionRow } from './fixtures/derivMock.js';
import { mockDrafts } from './fixtures/draftsMock.js';

test.setTimeout(90_000);

const SYM = 'NIFTY27DEC25000CE';
const SPOT = 25000;

// A tent: the expiry maximum is exactly at spot.
function strategy() {
  const payoff = Array.from({ length: 81 }, (_, i) => {
    const s = SPOT * (0.9 + i * 0.0025);
    const v = 5000 - Math.abs(s - SPOT) * 4;
    return { spot: s, today_value: v / 3, expiry_value: v };
  });
  return {
    underlying: 'NIFTY', spot: SPOT, spot_prev_close: SPOT - 100,
    spot_anchor_contract: 'NIFTY_TEST_SPOT_ANCHOR', spot_source: 'futures',
    legs: [{ symbol: SYM, qty: -1, strike: SPOT, opt_type: 'CE',
      greeks: { delta: -0.5, gamma: 0.01, theta: 0.3, vega: 0.2, rho: 0.01 } }],
    payoff, risk: { breakevens: [23750, 26250] }, breakevens: [23750, 26250],
    span_sigmas: 2.5, span_pct: 0.1,
    pnl_at_spot: 1600, exp_pnl_at_spot: 5000, days_to_expiry: 0.2, iv: 0.2,
    aggregate_greeks: { delta: -1, gamma: 0.02, theta: 0.3, vega: 0.2, rho: 0.01 },
  };
}

const box = (loc) => loc.evaluate((el) => el.getBoundingClientRect().toJSON());

for (const [name, viewport] of [['desktop', { width: 1400, height: 900 }], ['phone', { width: 375, height: 800 }]]) {
  test(`${name}: stat box clears the y labels and the spot pill clears the peak`, async ({ page }) => {
    await page.setViewportSize(viewport);
    await loginAsAdmin(page);
    await mockMarketStatus(page);
    await page.route('**/api/quotes/stream', (r) => r.abort());
    await mockDerivativesApi(page, {
      strategy: strategy(), rows: [optionRow({ symbol: SYM, qty: -1 })],
      items: [{ s: SYM, e: 'NFO', t: 'CE', ls: 25, ts: 0.05, u: 'NIFTY', x: '2027-12-30', k: SPOT }],
    });
    await page.goto('/admin/derivatives?u=NIFTY', { waitUntil: 'domcontentloaded' });
    const card = page.locator('.opt-payoff').first();
    const pill = card.locator('.payoff-spot-pill-ring');
    await expect(pill).toBeVisible({ timeout: 45_000 });
    const stats = card.locator('.payoff-stats');
    await expect(stats.locator('.ps-k').first()).toBeVisible();

    const s = await box(stats);
    const yLabels = await card.locator('svg.payoff-svg text[transform^="rotate(-45"]').evaluateAll(
      (els) => els.map((e) => e.getBoundingClientRect().right));
    expect(yLabels.length).toBeGreaterThan(1);
    if (name === 'phone') {
      // Narrow chart: the stats are off the plot altogether.
      const svg = await box(card.locator('svg.payoff-svg').first());
      expect(s.bottom).toBeLessThanOrEqual(svg.top);
    } else {
      expect(s.left).toBeGreaterThanOrEqual(Math.max(...yLabels) - 0.5);
    }

    const p = await box(pill);
    const curve = await box(card.locator('svg.payoff-svg-fg path[stroke="var(--c-sky)"][d^="M"]').first());
    expect(curve.top).toBeGreaterThanOrEqual(p.bottom);
    // Pill and stat box never stack.
    expect(s.bottom <= p.top || s.top >= p.bottom || p.left >= s.right || p.right <= s.left).toBe(true);
  });
}

// One draft leg with a premium of 100 x 75 = 7,500. SELL: the expiry maximum is
// the credit. BUY: the expiry minimum is the cost. A put is flat on the right,
// right where the label is drawn.
async function openNetCost(page, { side = 'SELL', type = 'CE', viewport, offset = 0, scale = 1, rows = [], label = /(Credit|Cost) ₹7,500/ }) {
  await page.setViewportSize(viewport);
  await loginAsAdmin(page);
  await mockMarketStatus(page);
  await page.route('**/api/quotes/stream', (r) => r.abort());
  const sign = side === 'SELL' ? 1 : -1;
  const dir = type === 'CE' ? 1 : -1;
  const payoff = Array.from({ length: 81 }, (_, i) => {
    const s = SPOT * (0.9 + i * 0.0025);
    const v = sign * (7500 - Math.max((s - SPOT) * dir, 0) * 7.5);
    return { spot: s, today_value: (v / 2 + offset) * scale, expiry_value: (v + offset) * scale };
  });
  const sym = `NIFTY27DEC25000${type}`;
  const base = strategy();
  await mockDerivativesApi(page, {
    rows,
    strategy: {
      ...base, payoff, breakevens: [23750, 26250],
      risk: { breakevens: [23750, 26250], pop: 0.62, ev: 1200, max_profit: 7500, max_loss: -187500 },
      legs: [{ ...base.legs[0], symbol: sym, opt_type: type, qty: -sign * 75 }],
    },
    items: [{ s: sym, e: 'NFO', t: type, ls: 75, ts: 0.05, u: 'NIFTY', x: '2027-12-30', k: SPOT }],
  });
  await mockDrafts(page, [{ id: 9601, symbol: sym, exchange: 'NFO', quantity: 75, initial_price: 100, account: 'ZG0790', transaction_type: side }]);
  await page.goto('/admin/derivatives?u=NIFTY', { waitUntil: 'domcontentloaded' });
  const card = page.locator('.opt-payoff').first();
  if (label) await expect(card.locator('svg.payoff-svg text').filter({ hasText: label })).toBeAttached({ timeout: 45_000 });
  await expect(card.locator('.payoff-toggle-stack button')).toHaveCount(2);
  await expect(card.locator('.payoff-spot-pill-ring')).toBeVisible();
  return card;
}

const OVERLAYS = '.payoff-toggle-stack button, .payoff-reset, .payoff-spot-pill-ring, .payoff-exp-pill-ring, .payoff-day-pnl-pill, .payoff-stats';

/** Names of overlays the net-cost label collides with, plus 'curve' / 'outside'. Empty = readable. */
const labelClashes = (card) => card.evaluate((root, overlays) => {
  const label = [...root.querySelectorAll('svg.payoff-svg text')].find((t) => /(Credit|Cost) ₹/.test(t.textContent));
  const l = label.getBoundingClientRect();
  const hit = (b) => l.left < b.right && b.left < l.right && l.top < b.bottom && b.top < l.bottom;
  const out = [...root.querySelectorAll(overlays)].filter((e) => hit(e.getBoundingClientRect()))
    .map((e) => e.getAttribute('class'));
  const svg = root.querySelector('svg.payoff-svg').getBoundingClientRect();
  if (l.left < svg.left || l.right > svg.right || l.top < svg.top || l.bottom > svg.bottom) out.push('outside');
  const curves = [...root.querySelectorAll('svg.payoff-svg-fg path.data-path[fill="none"]')];
  if (!curves.length) out.push('no curve found');
  for (const path of curves) {
    const m = path.getScreenCTM();
    const len = path.getTotalLength();
    for (let d = 0; d <= len; d += 2) {
      const q = path.getPointAtLength(d).matrixTransform(m);
      if (q.x > l.left && q.x < l.right && q.y > l.top + 1 && q.y < l.bottom - 1) { out.push('curve'); break; }
    }
  }
  return out;
}, OVERLAYS);

const VIEWPORTS = {
  desktop: { width: 1400, height: 900 }, phone: { width: 375, height: 800 }, 'phone 320': { width: 320, height: 700 },
  landscape: { width: 844, height: 390 }, 'small landscape': { width: 667, height: 375 },
};

for (const [name, viewport] of Object.entries(VIEWPORTS)) {
  for (const [kind, side, type] of [['short call', 'SELL', 'CE'], ['short put', 'SELL', 'PE'], ['long call', 'BUY', 'CE'], ['long put', 'BUY', 'PE']]) {
    test(`${name}: ${kind} net-cost label is clear of buttons, pills, stats and curve`, async ({ page }) => {
      const card = await openNetCost(page, { side, type, viewport });
      await expect.poll(() => labelClashes(card)).toEqual([]);
    });
  }
}

/** Layout facts of the stats against the chart. */
const statsLayout = (card) => card.evaluate((root) => {
  const stats = root.querySelector('.payoff-stats');
  const stack = root.querySelector('.payoff-svg-stack').getBoundingClientRect();
  const s = stats.getBoundingClientRect();
  const cells = [...stats.querySelectorAll('.ps-k, .ps-v')].filter((e) => e.getClientRects().length);
  const rects = cells.map((e) => e.getBoundingClientRect());
  let stacked = 0;
  for (let i = 0; i < rects.length; i++) {
    for (let j = i + 1; j < rects.length; j++) {
      const a = rects[i], b = rects[j];
      if (a.left < b.right - 1 && b.left < a.right - 1 && a.top < b.bottom - 1 && b.top < a.bottom - 1) stacked++;
    }
  }
  return {
    chartW: stack.width, chartH: stack.height, above: s.bottom <= stack.top,
    cells: cells.length, stacked,
    clipped: rects.filter((r) => r.left < s.left - 0.5 || r.right > s.right + 0.5).length,
    overflow: stats.scrollWidth - stats.clientWidth,
    offscreen: s.right > window.innerWidth,
  };
});

for (const width of [320, 360, 390, 430]) {
  test(`${width}px: stats strip sits above the chart with nothing clipped`, async ({ page }) => {
    const card = await openNetCost(page, { viewport: { width, height: 800 } });
    await expect.poll(async () => (await statsLayout(card)).above).toBe(true);
    const f = await statsLayout(card);
    expect(f.cells).toBeGreaterThanOrEqual(8);
    expect([f.stacked, f.clipped, f.offscreen]).toEqual([0, 0, false]);
    expect(f.overflow).toBeLessThanOrEqual(0);
    expect(f.chartH).toBeGreaterThanOrEqual(240);
    // The strip keeps the label explanations.
    await card.locator('.payoff-stats .ps-k').first().click();
    await expect(page.locator('#ps-hint-ltp')).toBeVisible();
  });
}

test('resizing the window moves the stats at a 500px chart width, both ways', async ({ page }) => {
  const card = await openNetCost(page, { viewport: { width: 1400, height: 900 } });
  const cellCount = (await statsLayout(card)).cells;
  const seen = new Set();
  for (const width of [844, 667, 560, 530, 520, 500, 430, 530, 1400]) {
    await page.setViewportSize({ width, height: 800 });
    await expect.poll(async () => {
      const f = await statsLayout(card);
      return f.above === (f.chartW <= 500) && f.cells === cellCount;
    }, { message: `width ${width}` }).toBe(true);
    seen.add((await statsLayout(card)).above);
  }
  expect(seen.size).toBe(2);
});

for (const name of ['desktop', 'phone', 'small landscape']) {
  test(`${name}: reset zoom sits inside the plot, clear of the overlays, and works`, async ({ page }) => {
    const card = await openNetCost(page, { viewport: VIEWPORTS[name] });
    const svg = card.locator('svg.payoff-svg').first();
    await svg.scrollIntoViewIfNeeded();
    await svg.hover();
    await page.mouse.wheel(0, -200);
    const reset = card.locator('.payoff-reset');
    await expect(reset).toBeVisible();
    const r = await box(reset);
    const plot = await box(card.locator('.payoff-svg-stack'));
    expect(r.top).toBeGreaterThanOrEqual(plot.top);
    expect(r.bottom).toBeLessThanOrEqual(plot.bottom);
    for (const o of await card.locator('.payoff-toggle-stack button, .payoff-stats').all()) {
      const b = await box(o);
      expect(r.left < b.right && b.left < r.right && r.top < b.bottom && b.top < r.bottom).toBe(false);
    }
    await reset.click();
    await expect(reset).toHaveCount(0);
  });
}

const wheelZoom = async (page, card, atX = 0.5, steps = 1) => {
  const svg = card.locator('svg.payoff-svg').first();
  await svg.scrollIntoViewIfNeeded();
  const b = await svg.boundingBox();
  await page.mouse.move(b.x + b.width * atX, b.y + b.height / 2);
  for (let i = 0; i < steps; i++) await page.mouse.wheel(0, -200);
};

// Zoomed (reset button shown) and with the curve shifted, which moves the net
// cost line towards either edge of the plot.
for (const name of ['desktop', 'phone', 'small landscape']) {
  for (const [kind, side, type] of [['short call', 'SELL', 'CE'], ['short put', 'SELL', 'PE'], ['long call', 'BUY', 'CE'], ['long put', 'BUY', 'PE']]) {
    test(`${name}: ${kind} net-cost label stays clear while zoomed`, async ({ page }) => {
      const card = await openNetCost(page, { side, type, viewport: VIEWPORTS[name] });
      await wheelZoom(page, card);
      await expect(card.locator('.payoff-reset')).toBeVisible();
      await expect.poll(() => labelClashes(card)).toEqual([]);
    });
  }
  for (const [kind, side, offset] of [['credit above the peak', 'SELL', -700], ['credit low in the plot', 'SELL', 30000],
    ['cost below the trough', 'BUY', 700], ['cost high in the plot', 'BUY', -30000]]) {
    test(`${name}: ${kind}, label stays clear`, async ({ page }) => {
      const card = await openNetCost(page, { side, offset, viewport: VIEWPORTS[name] });
      await expect.poll(() => labelClashes(card)).toEqual([]);
    });
  }
}

// Spot panned out of view: the strip then carries every row, with lakh figures.
for (const width of [320, 360]) {
  test(`${width}px: strip with every row and long values fits, reset still works`, async ({ page }) => {
    const rows = [optionRow({ symbol: SYM, qty: -7500, avgCost: 400, ltp: 100,
      extra: { model_day_pnl: -1234567, realised: 987654, prev_close: 300 } })];
    const card = await openNetCost(page, { viewport: { width, height: 800 }, scale: 100, rows, label: null });
    const before = (await statsLayout(card)).chartH;
    await wheelZoom(page, card, 0.03, 8);
    await expect(card.locator('.payoff-spot-pill-ring')).toHaveCount(0);
    await expect.poll(async () => (await statsLayout(card)).cells).toBeGreaterThanOrEqual(16);
    const f = await statsLayout(card);
    const labels = await card.locator('.payoff-stats .ps-k').allInnerTexts();
    console.log(width, f, labels.join(','), await card.locator('.payoff-stats .ps-v').allInnerTexts());
    expect([f.above, f.stacked, f.clipped, f.offscreen]).toEqual([true, 0, 0, false]);
    expect(f.overflow).toBeLessThanOrEqual(0);
    expect(f.chartH).toBeGreaterThanOrEqual(before - 1);
    await card.locator('.payoff-reset').click();
    await expect(card.locator('.payoff-reset')).toHaveCount(0);
  });
}
