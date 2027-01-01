/**
 * Payoff chart overlays stay off the data (issue 165): the stat box sits right
 * of the y-axis labels, and the spot pill sits above the plot, so it cannot
 * cover the expiry curve's peak when spot is at the maximum.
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
      // Narrow chart: the stats are a strip above the chart, off the plot entirely (issue 214).
      const svg = await box(card.locator('svg.payoff-svg').first());
      expect(s.bottom).toBeLessThanOrEqual(svg.top);
      expect(s.right).toBeLessThanOrEqual(viewport.width);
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

const DRAFT = { id: 9601, symbol: SYM, exchange: 'NFO', quantity: 75, initial_price: 100, account: 'ZG0790' };
const overlap = (a, b) => a.left < b.right && b.left < a.right && a.top < b.bottom && b.top < a.bottom;

for (const [vpName, viewport] of [['desktop', { width: 1400, height: 900 }], ['phone', { width: 375, height: 800 }]]) {
  for (const [kind, side] of [['Credit', 'SELL'], ['Cost', 'BUY']]) {
    test(`${vpName}: ${kind} label clears the Holdings/Draft buttons and the pills`, async ({ page }) => {
      await page.setViewportSize(viewport);
      await loginAsAdmin(page);
      await mockMarketStatus(page);
      await page.route('**/api/quotes/stream', (r) => r.abort());
      const sign = side === 'SELL' ? 1 : -1;
      const base = strategy();
      // Premium 100 x 75 = 7,500: the curve tops out at the credit (or bottoms out at the cost).
      const payoff = base.payoff.map((p) => {
        const v = sign * (7500 - Math.max(p.spot - SPOT, 0) * 75);
        return { spot: p.spot, today_value: v / 2, expiry_value: v };
      });
      await mockDerivativesApi(page, {
        rows: [], strategy: { ...base, payoff, legs: [{ ...base.legs[0], qty: -sign * 75 }] },
        items: [{ s: SYM, e: 'NFO', t: 'CE', ls: 75, ts: 0.05, u: 'NIFTY', x: '2027-12-30', k: SPOT }],
      });
      await mockDrafts(page, [{ ...DRAFT, transaction_type: side }]);
      await page.goto('/admin/derivatives?u=NIFTY', { waitUntil: 'domcontentloaded' });
      const card = page.locator('.opt-payoff').first();
      const label = card.locator('.payoff-net-cost-label');
      await expect(label).toHaveText(new RegExp(`${kind} ₹7,500`), { timeout: 45_000 });
      await expect(card.locator('.payoff-toggle-stack')).toBeVisible();
      const l = await box(label);
      const line = await label.evaluate((el) => el.previousElementSibling?.getBoundingClientRect().top ?? NaN);
      if (kind === 'Credit') expect(l.top).toBeGreaterThanOrEqual(line);
      else expect(l.bottom).toBeLessThanOrEqual(line + 1);
      for (const b of await card.locator('.payoff-toggle-stack button, .payoff-spot-pill-ring, .payoff-exp-pill-ring, .payoff-day-pnl-pill').all()) {
        expect(overlap(l, await box(b))).toBe(false);
      }
    });
  }
}
