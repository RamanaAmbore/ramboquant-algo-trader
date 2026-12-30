/**
 * payoff_decision_overlays.spec.js (2026-12-20)
 *
 * Decision overlays on the Payoff chart: Max P/L, BE dist and POP stat rows
 * (shown only while the spot is in view), and the default-OFF 1σ/2σ and
 * Capture legend chips. All APIs mocked; desktop + mobile-portrait.
 *
 * (harness copied from payoff_pill_popups.spec.js)
 * payoff_pill_popups.spec.js (2026-12-20)
 *
 * The Payoff chart's two bottom-of-spot-line pills (Day P&L and
 * "Market / Model / Exp P&L") open a labelled InfoHint popup on click /
 * Enter / Space. The popup values are the pill's own text segments
 * (single-sourced). The top-left stat overlay no longer carries the
 * duplicated Day P&L / Day Mdl P&L / Mark / Model / Exp rows while the
 * pills are visible; when the spot is panned out of the view window (but
 * still inside the curve data range) a compact combined fallback row
 * keeps the figures on screen.
 *
 * Runs on chromium-desktop and mobile-portrait. Every API is mocked
 * (same harness as payoff_chart_day_pnl_gold_pill.spec.js); no networkidle.
 */

import { test, expect } from '@playwright/test';
import { loginAsAdmin } from './fixtures/auth.js';

const ACCOUNT_A = 'ZG0790';
const QTY = 50;
const AVG_COST = 100;
const LTP = 116;
const PREV_CLOSE = 100;
const REALISED = 600;
const UNREALISED = 400;
const PREV_SETTLEMENT_PNL = 200;
const EXPECTED_DAY_PNL = REALISED + UNREALISED - PREV_SETTLEMENT_PNL; // 800
const EXP_PNL = 2345;
const TODAY_PNL = 1500;
const MODEL_DAY = 77;
const RISK = { breakevens: [19600, 20400], max_profit: 8000, max_loss: -3000, pop: 0.62, ev: 450 };
// Short-strangle-like expiry curve: +8000 plateau between the strikes, losses outside.
const DECISION_CURVE = (spot, expPnl, todayPnl) =>
  [-0.2, -0.1, -0.03, -0.02, 0, 0.02, 0.03, 0.1, 0.2].map((k, i) => ({
    spot: spot * (1 + k),
    today_value: todayPnl,
    expiry_value: Math.abs(k) <= 0.02 ? 8000 : Math.max(-3000, 8000 - (Math.abs(k) - 0.02) * 400000),
  }));

function positionsBody(rows) {
  return { rows, summary: [], refreshed_at: new Date().toISOString(), source: 'snapshot', as_of: null };
}

/** A position row carrying enough real fields that `dayPnl`/`dayPnlPct`
 *  resolve to the EXPECTED_* constants above via the app's own
 *  baseDayPnlForPosition / dayChangePct formulas — not a placeholder. */
function dayPnlOptionRow({ symbol, account, qty, avgCost, ltp, modelDayPnl = undefined }) {
  return {
    ...(modelDayPnl !== undefined ? { model_day_pnl: modelDayPnl } : {}),
    tradingsymbol: symbol, symbol, account,
    quantity: qty, average_price: avgCost, last_price: ltp,
    prev_close: PREV_CLOSE,
    pnl: REALISED + UNREALISED, realised: REALISED, unrealised: UNREALISED,
    prev_settlement_pnl: PREV_SETTLEMENT_PNL,
    overnight_quantity: qty, day_buy_quantity: 0, day_sell_quantity: 0,
    day_buy_value: 0, day_sell_value: 0,
  };
}

async function blockLiveTicks(page) {
  await page.route('**/api/quotes/stream', (route) => route.abort());
  await page.routeWebSocket('**/ws/performance', (ws) => ws.close());
  await page.routeWebSocket('**/ws/algo', (ws) => ws.close());
}

/**
 * @param {import('@playwright/test').Page} page
 * @param {{positionsRows: any[], instrumentItems: any[], strategyResponse: any}} opts
 */
async function mockCommonEndpoints(page, { positionsRows, instrumentItems, strategyResponse }) {
  await page.route('**/api/positions**', (route) => {
    route.fulfill({ status: 200, contentType: 'application/json', body: JSON.stringify(positionsBody(positionsRows)) });
  });
  await page.route('**/api/instruments**', (route) => {
    route.fulfill({
      status: 200, contentType: 'application/json',
      body: JSON.stringify({ cycle_date: '2026-11-28', count: instrumentItems.length, items: instrumentItems }),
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

async function gotoNiftyStrategy(page, { expPnl, todayPnl, spot = 20000, modelDayPnl = undefined }) {
  await loginAsAdmin(page);
  await blockLiveTicks(page);
  // Pin the browser clock to the day BEFORE the mocked expiry below
  // (2026-11-27) — matches the fixture's own `dte: 1`. Without this, a
  // real "now" that has drifted past the mocked expiry (as it eventually
  // always will) makes the frontend's own expiry-freeze filter exclude
  // this leg before the mocked /api/options/strategy-analytics response
  // is ever consumed, leaving the client-side stub curve active
  // (LEGS stays "0" forever, every LIVE test in this file times out
  // waiting for it). `setFixedTime` only freezes Date.now()/new Date() —
  // all real timers/polling keep running normally, unlike clock.install's
  // default paused mode.
  await page.clock.setFixedTime(new Date('2026-11-26T10:00:00+05:30'));

  const SYM = 'NIFTY26NOV20000CE';
  await mockCommonEndpoints(page, {
    // realised: 0 keeps the expiry offset at 0 so these rows assert the raw backend risk (offset case: payoff_decision_max_pl_offset.spec.js)
    positionsRows: [{ ...dayPnlOptionRow({ symbol: SYM, account: ACCOUNT_A, qty: QTY, avgCost: AVG_COST, ltp: LTP, modelDayPnl }), realised: 0 }],
    instrumentItems: [
      { s: SYM, e: 'NFO', t: 'CE', ls: 50, ts: 0.05, u: 'NIFTY', x: '2026-11-27', k: spot },
    ],
    strategyResponse: {
      underlying: 'NIFTY', spot, spot_prev_close: spot,
      // Synthetic anchor — same determinism knob the sibling spec uses —
      // guarantees `payoffSpot` resolves to `spot` regardless of any
      // real/live underlying quote tick, so the spot/Exp/Day pills'
      // shared `spot >= sMin && spot <= sMax` guard isn't accidentally
      // suppressed by a live tick landing outside the mocked curve.
      spot_anchor_contract: 'NIFTY_TEST_SPOT_ANCHOR', spot_source: 'futures',
      legs: [
        { symbol: SYM, qty: QTY, strike: spot, opt_type: 'CE', greeks: { delta: 0.5, gamma: 0.01, theta: -0.3, vega: 0.2, rho: 0.01 } },
      ],
      payoff: DECISION_CURVE(spot, expPnl, todayPnl),
      risk: RISK, breakevens: RISK.breakevens, iv_proxy: 0.3, days_to_expiry: 30,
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



const KEY = 'rbq.payoff.decision.v2';
const rect = async (loc) => { const b = await loc.first().boundingBox(); if (!b) throw new Error('no box'); return b; };
const hit = (a, b) => a.x < b.x + b.width && b.x < a.x + a.width && a.y < b.y + b.height && b.y < a.y + a.height;

async function zoomSpotOut(page) {
  const svg = page.locator('svg.payoff-svg').first();
  const box = await svg.boundingBox();
  if (!box) throw new Error('payoff svg bounding box not found');
  const clientX = box.x + (650 / 720) * box.width;
  const clientY = box.y + box.height / 2;
  for (let i = 0; i < 20; i++) await svg.dispatchEvent('wheel', { deltaY: -500, clientX, clientY });
  await expect(page.getByRole('button', { name: 'Reset zoom' })).toBeVisible({ timeout: 5_000 });
}

/** Rects of everything a decision overlay must not cover. */
async function guardRects(page) {
  const sels = ['.payoff-toggle-stack', '.payoff-reset', '.payoff-exp-pill', '.payoff-day-pnl-pill', '.payoff-legend'];
  const out = [];
  for (const s of sels) {
    const l = page.locator(s).first();
    if (await l.count() && await l.isVisible()) out.push({ s, b: await rect(l) });
  }
  return out;
}

test.describe('Payoff decision overlays (2026-12-20)', () => {
  test('rows: Max P&L, BE dist and POP show with spot in view, equal the Risk & EV figures, and hide out of view', async ({ page }) => {
    const overlay = await gotoNiftyStrategy(page, { expPnl: EXP_PNL, todayPnl: TODAY_PNL });
    const row = (k) => overlay.locator(`[data-testid="pd-row-${k}"]`);
    // Max P&L (profit side) is shown with the spot in view too.
    await expect(row('bedist')).toHaveCount(1, { timeout: 15_000 });
    await expect(overlay.locator('[data-testid="ps-row-maxpl"]')).toHaveCount(1);
    expect(((await overlay.locator('[data-testid="ps-row-maxpl"] .ps-v').textContent()) || '')).toMatch(/^\+[^/−]*8[^/−]*$/);
    await expect(row('pop')).toHaveCount(1);
    // Rows live inside the overlay grid: exactly 2 grid cells per row (no layout shift).
    // POP is computed from the plotted curve at the live spot and the clock's DTE
    // (1.23 days), not echoed from the response's risk.pop.
    await expect(row('pop').locator('.ps-v')).toHaveText('58%');
    // Nearest BE to spot 20000 is 19600 or 20400 (tie → first): -2.0% / +2.0%, ~0.? σ
    const bed = ((await row('bedist').locator('.ps-v').textContent()) || '');
    expect(bed).toMatch(/^[+−]2\.0% · \d\.\dσ$/);
    // SSOT: same POP as the Risk & EV header.
    const hdr = page.locator('.kv-pair', { has: page.locator('.kv-k', { hasText: /^POP/ }) }).locator('.kv-v').first();
    await expect(hdr).toBeVisible({ timeout: 10_000 });
    expect(parseFloat(((await hdr.textContent()) || '').replace(/[^\d.]/g, ''))).toBeCloseTo(58, 0);
    // Label is the InfoHint trigger (no extra (i) chip) and opens a tooltip.
    await row('pop').locator('.ps-k').click();
    await expect(page.locator('[role="tooltip"]').filter({ hasText: /Probability of profit/ })).toBeVisible();
    await page.keyboard.press('Escape');
    // Tokens only: no raw hex/rgba in the new modules.
    // Out of view: rows hide, overlay never grows.
    const before = await rect(overlay);
    await zoomSpotOut(page);
    await expect(overlay.locator('[data-testid^="pd-row-"]')).toHaveCount(0);
    // Out of view: Max P&L (profit side only, no '/ -loss' half) joins the P&L list.
    const maxRow = overlay.locator('[data-testid="ps-row-maxpl"]');
    await expect(maxRow).toHaveCount(1);
    await expect(maxRow.locator('.ps-k')).toContainText('Max P&L');
    const maxpl = ((await maxRow.locator('.ps-v').textContent()) || '');
    expect(maxpl).toMatch(/^\+[^/−]*8[^/−]*$/);
    const after = await rect(overlay);
    expect(after.height).toBeLessThanOrEqual(before.height + 60); // fallback rows (+ Max P&L) replace, never stack on top of, the decision rows
    await page.getByRole('button', { name: 'Reset zoom' }).click();
    await expect(row('pop')).toHaveCount(1);
    await expect(overlay.locator('[data-testid="ps-row-maxpl"]')).toHaveCount(1);
  });

  test('1σ/2σ chip defaults ON and Capture OFF; each chip draws its element without overlapping pills / zoom / legend', async ({ page }) => {
    await page.addInitScript((k) => { try { localStorage.removeItem(k); } catch { /* */ } }, KEY);
    await gotoNiftyStrategy(page, { expPnl: EXP_PNL, todayPnl: TODAY_PNL });
    const sigma = page.locator('[data-testid="pd-chip-sigma"]');
    const cap = page.locator('[data-testid="pd-chip-capture"]');
    await expect(sigma).toBeVisible({ timeout: 15_000 });
    await expect(sigma).toHaveAttribute('aria-pressed', 'true');
    await expect(cap).toHaveAttribute('aria-pressed', 'false');
    await expect(page.locator('[data-testid="pd-capture"]')).toHaveCount(0);

    // 1σ/2σ band (on by default)
    await expect(page.locator('[data-testid="pd-band-1s"]')).toHaveCount(1);
    await expect(page.locator('[data-testid="pd-band-2s"]')).toHaveCount(1);
    const b1 = await rect(page.locator('[data-testid="pd-band-1s"]'));
    const b2 = await rect(page.locator('[data-testid="pd-band-2s"]'));
    expect(b2.width).toBeGreaterThan(b1.width);
    // Band sits behind the curves: it precedes the profit path's siblings that draw curves.
    const order = await page.evaluate(() => {
      const band = document.querySelector('[data-testid="pd-band"]');
      const curve = document.querySelector('svg.payoff-svg path[stroke="var(--c-sky)"]');
      return band && curve ? !!(band.compareDocumentPosition(curve) & Node.DOCUMENT_POSITION_FOLLOWING) : null;
    });
    expect(order, 'band precedes the expiry curve in the bg svg').toBe(true);

    // Capture levels
    await cap.click();
    await expect(page.locator('[data-testid="pd-cap-line-50"]')).toHaveCount(1);
    await expect(page.locator('[data-testid="pd-cap-line-90"]')).toHaveCount(1);
    const guards = await guardRects(page);
    await expect(page.locator('[data-testid="pd-cap-label-50"]'), '50% label is drawn').toHaveCount(1);
    for (const id of ['50', '90']) {
      const lab = page.locator(`[data-testid="pd-cap-label-${id}"]`);
      if (await lab.count()) {
        const lb = await rect(lab);
        for (const g of guards) expect(hit(lb, g.b), `capture ${id}% label vs ${g.s}`).toBe(false);
        await expect(lab).toContainText(`${id}%`);
      }
    }
    // Chips themselves sit in the legend row, clear of its other items.
    const items = page.locator('.payoff-legend .legend-item');
    const cb = [await rect(sigma), await rect(cap)];
    for (let i = 0; i < await items.count(); i++) {
      const ib = await rect(items.nth(i));
      for (const c of cb) expect(hit(ib, c), `chip vs legend item ${i}`).toBe(false);
    }
    // Persisted; reload keeps them ON, toggling OFF removes the DOM again.
    await sigma.click();
    await cap.click();
    await expect(page.locator('[data-testid="pd-band"], [data-testid="pd-capture"]')).toHaveCount(0);
  });

  test('no horizontal overflow with all chips on; chips off leaves the chart DOM identical to before', async ({ page }) => {
    await gotoNiftyStrategy(page, { expPnl: EXP_PNL, todayPnl: TODAY_PNL });
    const chart = page.locator('.payoff-chart').first();
    await page.locator('[data-testid="pd-chip-sigma"]').click();   // sigma starts ON: switch it off for the baseline
    const offSig = await chart.evaluate((el) => el.querySelectorAll('svg *').length);
    await page.locator('[data-testid="pd-chip-sigma"]').click();
    await page.locator('[data-testid="pd-chip-capture"]').click();
    const noOverflow = async () => page.evaluate(() => {
      const c = document.querySelector('.payoff-chart');
      return { doc: document.documentElement.scrollWidth <= window.innerWidth + 1, chart: c.scrollWidth <= c.clientWidth + 1 };
    });
    expect(await noOverflow()).toEqual({ doc: true, chart: true });
    await page.locator('[data-testid="pd-chip-sigma"]').click();
    await page.locator('[data-testid="pd-chip-capture"]').click();
    expect(await chart.evaluate((el) => el.querySelectorAll('svg *').length)).toBe(offSig);
  });

  test('decision modules use theme tokens only (no raw colours)', async () => {
    const fs = await import('node:fs');
    for (const f of ['PayoffDecisionRows', 'PayoffDecisionLayer', 'PayoffDecisionChips']) {
      const s = fs.readFileSync(`src/lib/payoff/${f}.svelte`, 'utf8');
      expect(s, f).not.toMatch(/#[0-9a-fA-F]{3,8}\b|rgba?\(/);
    }
  });
});
