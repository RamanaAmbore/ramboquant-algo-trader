/**
 * Chart text keeps its size when a chart grows (#178).
 *
 * Every hand-rolled SVG chart draws with 1 viewBox unit = 1 CSS px
 * (lib/actions/chartSize.js), so in full screen or a larger window only the
 * plot area grows. Each case measures the screen transform and the rendered
 * axis font sizes, small versus large.
 */
import { test, expect } from '@playwright/test';
import { mockChartPageEnv } from './fixtures/chartPageEnv.js';
import { mockDerivativesApi } from './fixtures/derivMock.js';
import { loginAsAdmin } from './fixtures/auth.js';

test.setTimeout(120_000);

const json = (body) => ({ status: 200, contentType: 'application/json', body: JSON.stringify(body) });
// By project, not by the current viewport: `resized()` changes the viewport.
const isPhone = () => test.info().project.name === 'mobile-portrait';

/** Screen scale, rendered axis font sizes (px) and plot size of one chart svg. */
async function measure(svg) {
  await svg.scrollIntoViewIfNeeded();
  await svg.page().waitForTimeout(400);
  return svg.evaluate((el) => {
    const m = el.getScreenCTM();
    const texts = [...el.querySelectorAll('text')];
    const fonts = texts.map((t) => {
      const c = t.getScreenCTM();
      return `${(parseFloat(getComputedStyle(t).fontSize) * Math.hypot(c.a, c.b)).toFixed(1)}x${(parseFloat(getComputedStyle(t).fontSize) * Math.hypot(c.c, c.d)).toFixed(1)}`;
    });
    const bg = el.querySelector('rect.chart-bg')?.getBoundingClientRect() ?? el.getBoundingClientRect();
    return { a: m.a, d: m.d, fonts: [...new Set(fonts)].sort(), w: bg.width, h: bg.height };
  });
}

function log(name, state, v) {
  console.log(`MEASURE ${test.info().project.name} ${name} ${state} a=${v.a.toFixed(3)} d=${v.d.toFixed(3)} fonts=${v.fonts.join(',')} plot=${v.w.toFixed(0)}x${v.h.toFixed(0)}`);
}

function expectUnscaled(name, v) {
  expect.soft(v.a, `${name}: horizontal scale`).toBeCloseTo(1, 1);
  expect.soft(v.d, `${name}: vertical scale`).toBeCloseTo(1, 1);
}

/** Labels that keep their size must not run into each other. */
async function expectNoOverlap(svg, name) {
  const hits = await svg.evaluate((el) => {
    const boxes = [...el.querySelectorAll('text')]
      .filter((t) => !t.getAttribute('transform') && t.textContent.trim())
      .map((t) => ({ s: t.textContent.trim(), r: t.getBoundingClientRect() }));
    const out = [];
    boxes.forEach((p, i) => boxes.slice(i + 1).forEach((q) => {
      const x = Math.min(p.r.right, q.r.right) - Math.max(p.r.left, q.r.left);
      const y = Math.min(p.r.bottom, q.r.bottom) - Math.max(p.r.top, q.r.top);
      if (x > -2 && y > 2) out.push(`${p.s} | ${q.s}`); // side-by-side labels need 2px
    }));
    return out;
  });
  expect.soft(hits, `${name}: overlapping labels`).toEqual([]);
}

/** Centre x (screen px) of the hover crosshair. */
const crossX = (svg) => svg.locator('g.chart-crosshair line').first()
  .evaluate((l) => { const r = l.getBoundingClientRect(); return r.left + r.width / 2; });

async function hoverAt(page, svg, fx, fy = 0.5) {
  const b = await svg.boundingBox();
  const x = b.x + b.width * fx;
  // Twice: the first move may land on the previous popup, which closes it.
  await page.mouse.move(x, b.y + b.height * fy);
  await page.mouse.move(x + 0.5, b.y + b.height * fy);
  return x;
}

function payoffStrategy() {
  const spot = 25000;
  const payoff = Array.from({ length: 201 }, (_, i) => {
    const s = spot * (0.9 + i * 0.001);
    return { spot: s, today_value: (s - spot) * 4, expiry_value: (s - spot) * 5 - 500 };
  });
  return {
    underlying: 'NIFTY', spot, spot_prev_close: spot,
    spot_anchor_contract: 'NIFTY_TEST_SPOT_ANCHOR', spot_source: 'futures',
    legs: [{ symbol: 'NIFTY26DEC25000CE', qty: 1, strike: spot, opt_type: 'CE',
      greeks: { delta: 0.5, gamma: 0.01, theta: -0.3, vega: 0.2, rho: 0.01 } }],
    payoff, risk: { breakevens: [25100] }, breakevens: [25100],
    span_sigmas: 2.5, span_pct: 0.1,
    pnl_at_spot: 400, exp_pnl_at_spot: 100, days_to_expiry: 4.8, iv: 0.2,
    aggregate_greeks: { delta: 1, gamma: 0.02, theta: -0.3, vega: 0.2, rho: 0.01 },
  };
}

test('payoff chart: same text in full screen, hover, zoom and pin stay on their point', async ({ page }) => {
  await loginAsAdmin(page);
  await page.route('**/api/quotes/stream', (r) => r.abort());
  await mockDerivativesApi(page, { strategy: payoffStrategy() });
  if (isPhone()) await page.setViewportSize({ width: 375, height: 800 });
  await page.goto('/admin/derivatives?u=NIFTY', { waitUntil: 'domcontentloaded' });
  const card = page.locator('.opt-payoff').first();
  const svg = card.locator('svg.payoff-svg');
  await expect(svg).toBeVisible({ timeout: 45_000 });

  const normal = await measure(svg);
  log('payoff', 'normal', normal);
  expectUnscaled('payoff normal', normal);
  await expectNoOverlap(svg, 'payoff normal');

  // Pin a point, then grow the card: the crosshair stays on the same spot value.
  const b = await svg.boundingBox();
  await svg.click({ position: { x: b.width * 0.7, y: b.height * 0.5 } });
  const tip = card.locator('.payoff-hover-tooltip');
  await expect(tip).toBeVisible();
  const pinned = await tip.innerText();
  const pinnedAt = await crossFraction(svg);

  await card.getByRole('button', { name: /^Expand.* to fullscreen$/ }).first().click();
  await expect(card).toHaveClass(/fs-card-on/);
  const full = await measure(svg);
  log('payoff', 'full', full);
  expectUnscaled('payoff full', full);
  expect.soft(full.fonts).toEqual(normal.fonts);
  expect.soft(full.w * full.h, 'plot area grows').toBeGreaterThan(normal.w * normal.h * 1.1);
  expect.soft(await tip.innerText(), 'pinned values unchanged').toBe(pinned);
  expect.soft(await crossFraction(svg), 'pinned crosshair on the same spot').toBeCloseTo(pinnedAt, 2);
  await expectNoOverlap(svg, 'payoff full');
  await tip.dispatchEvent('pointerdown');
  await expect(tip).toHaveCount(0);
  await page.waitForTimeout(400); // dismiss suppresses hover for 350 ms

  // Hover: the crosshair lands on the pointer (within one payoff step).
  const step = full.w / 200 + 2;
  for (const fx of [0.3, 0.6, 0.85]) {
    const x = await hoverAt(page, svg, fx, 0.55);
    expect.soft(Math.abs(await crossX(svg) - x), `crosshair at ${fx}`).toBeLessThan(step);
  }

  // Zoom keeps the value under the cursor.
  const spotOf = async () => Number((await tip.innerText()).match(/SPOT\s*₹?([\d,.]+)/i)?.[1].replace(/,/g, ''));
  await hoverAt(page, svg, 0.7, 0.55);
  const before = await spotOf();
  await page.mouse.wheel(0, -200);
  await page.waitForTimeout(400);
  await hoverAt(page, svg, 0.7, 0.56);
  expect.soft(Math.abs(await spotOf() - before), 'value under cursor after zoom').toBeLessThan(60);

  await card.getByRole('button', { name: /^Restore .* to default size$/ }).first().click();
  await expect(card).not.toHaveClass(/fs-card-on/);
  const back = await measure(svg);
  expectUnscaled('payoff restored', back);
  expect.soft(Math.abs(back.w - normal.w)).toBeLessThan(2);
});

/** Where the crosshair sits across the plot, 0..1. */
const crossFraction = (svg) => svg.evaluate((el) => {
  const line = el.querySelector('g.chart-crosshair line').getBoundingClientRect();
  const plot = el.querySelector('rect.chart-bg').getBoundingClientRect();
  return (line.left + line.width / 2 - plot.left) / plot.width;
});

/** Small window, then a large one (charts with no full screen button). */
async function resized(page, svg, name) {
  const phone = isPhone();
  await page.setViewportSize(phone ? { width: 375, height: 800 } : { width: 1100, height: 800 });
  const small = await measure(svg);
  log(name, 'small', small);
  expectUnscaled(`${name} small`, small);
  await expectNoOverlap(svg, `${name} small`);
  await page.setViewportSize(phone ? { width: 800, height: 800 } : { width: 1600, height: 1000 });
  const large = await measure(svg);
  log(name, 'large', large);
  expectUnscaled(`${name} large`, large);
  expect.soft(large.fonts, `${name}: same font size`).toEqual(small.fonts);
  return { small, large };
}

test('market chart and intraday tick panel: same text when resized, hover follows the pointer', async ({ page }) => {
  await mockChartPageEnv(page);
  const ticks = Array.from({ length: 60 }, (_, i) => ({
    ts: new Date(Date.UTC(2026, 11, 18, 4, i)).toISOString(), ltp: 100 + Math.sin(i / 5) * 3, bid: 99, ask: 104,
  }));
  await page.route('**/api/charts/price-history**', (r) => r.fulfill(json({ ticks, events: [], kind: 'underlying' })));
  await page.goto(`/charts?symbol=${encodeURIComponent('NIFTY 50')}&mode=live`, { waitUntil: 'domcontentloaded' });
  const svg = page.locator('svg.cw-svg');
  await expect(svg).toBeVisible({ timeout: 45_000 });
  const { small, large } = await resized(page, svg, 'market');
  expect.soft(large.w).toBeGreaterThan(small.w * 1.2);
  const x = await hoverAt(page, svg, 0.5);
  expect.soft(Math.abs(await crossX(svg) - x), 'market crosshair').toBeLessThan(large.w / 100 + 4);

  await page.getByRole('button', { name: /^Intra/ }).first().click();
  const tick = page.locator('svg.cw-intraday-svg');
  await expect(tick).toBeVisible({ timeout: 30_000 });
  await resized(page, tick, 'intraday-ticks');
});

test('dashboard NAV, intraday and performance charts: same text when resized', async ({ page }) => {
  await mockChartPageEnv(page);
  await page.goto('/dashboard', { waitUntil: 'domcontentloaded' });
  for (const [tab, sel] of [['NAV', 'svg.nav-svg'], ['Intraday', 'svg.eq-svg'], ['Performance', 'svg.perf-svg']]) {
    await page.getByRole('tab', { name: tab, exact: true }).first().click();
    const svg = page.locator(sel).first();
    await expect(svg).toBeVisible({ timeout: 45_000 });
    const { small, large } = await resized(page, svg, tab);
    expect.soft(large.w, `${tab}: plot grows`).toBeGreaterThan(small.w);
    expect.soft(small.h, `${tab}: plot keeps a usable height`).toBeGreaterThan(60);
  }
});

test('price chart and equity curve: same text in full screen and when resized', async ({ page }) => {
  await loginAsAdmin(page);
  await page.goto('/ui-primitives', { waitUntil: 'domcontentloaded' });
  const host = page.getByTestId('dark').getByTestId('price-chart-demo');
  const svg = host.locator('svg.chart-svg');
  await expect(svg).toBeVisible({ timeout: 45_000 });
  if (isPhone()) await page.setViewportSize({ width: 375, height: 800 });
  const normal = await measure(svg);
  log('price', 'normal', normal);
  expectUnscaled('price normal', normal);
  await expectNoOverlap(svg, 'price normal');
  if (isPhone()) {
    await page.setViewportSize({ width: 360, height: 800 });
    await measure(svg);
    await expectNoOverlap(svg, 'price 360px');
    await page.setViewportSize({ width: 375, height: 800 });
  }
  // Same classes SimulatorPanel / ReplayPanel put on their chart card.
  await host.evaluate((el) => el.classList.add('fs-card-on'));
  const full = await measure(svg);
  log('price', 'full', full);
  expectUnscaled('price full', full);
  expect.soft(full.fonts).toEqual(normal.fonts);
  expect.soft(full.w * full.h).toBeGreaterThan(normal.w * normal.h * 1.5);
  await svg.click({ position: { x: (await svg.boundingBox()).width - 10, y: 40 } });
  await expect.soft(host.locator('.chart-popup')).toContainText('101');
  await host.evaluate((el) => el.classList.remove('fs-card-on'));
  await expect.soft(host.locator('.chart-popup'), 'stale popup is dropped on resize').toHaveCount(0);

  for (const [name, sel, points] of [
    ['equity-points', '[data-testid="chart-headers"] svg.eq-svg', 3],
    ['equity-ticks', '[data-testid="chart-series-demo"] svg.eq-svg', 60],
    ['multi-price', 'svg.mpc-svg', 60],
  ]) {
    const chart = page.getByTestId('dark').locator(sel);
    await resized(page, chart, name);
    const x = await hoverAt(page, chart, 0.5);
    const near = await chart.evaluate((el) => el.getBoundingClientRect().width); // snaps to the nearest point
    expect.soft(Math.abs(await crossX(chart) - x), `${name} crosshair`).toBeLessThan(near / (points - 1) + 3);
  }
});

test('strategy and investor history curves: same text when resized', async ({ page }) => {
  await loginAsAdmin(page);
  const rows = Array.from({ length: 30 }, (_, i) => ({
    as_of_date: `2026-11-${String(i + 1).padStart(2, '0')}`,
    total_pnl: i * 900, realised_pnl: i * 400, nav_share: 100000 + i * 900, firm_nav: 1000000, pnl: i,
  }));
  await page.route('**/api/strategies/**', (r) => {
    const url = r.request().url();
    if (url.includes('/snapshots')) return r.fulfill(json({ rows }));
    if (url.includes('/lots')) return r.fulfill(json({ rows: [], total_open: 0, total_closed: 0 }));
    if (url.includes('/metrics')) return r.fulfill(json({}));
    return r.fulfill(json({ id: 1, name: 'Demo strategy', slug: 'demo', is_active: true }));
  });
  await page.route('**/api/investor/**', (r) => r.fulfill(json(r.request().url().includes('/history')
    ? { rows }
    : { display_name: 'Demo', nav_share: 1, as_of_date: '2026-11-30', pnl: 1, share_pct: 1, firm_nav: 1 })));
  for (const [name, url, sel] of [['strategy', '/strategies/1', 'svg.strat-curve-svg'], ['investor', '/investor/demo-token', 'svg.ip-svg']]) {
    await page.goto(url, { waitUntil: 'domcontentloaded' });
    const svg = page.locator(sel);
    await expect(svg).toBeVisible({ timeout: 45_000 });
    await resized(page, svg, name);
  }
});
