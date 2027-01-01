/**
 * Payoff chart overlays stay off the data (issue 165): the stat box sits right
 * of the y-axis labels, and the spot pill sits above the plot, so it cannot
 * cover the expiry curve's peak when spot is at the maximum.
 */
import { test, expect } from '@playwright/test';
import { loginAsAdmin } from './fixtures/auth.js';
import { mockMarketStatus } from './fixtures/marketStatus.js';
import { mockDerivativesApi, optionRow } from './fixtures/derivMock.js';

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
    expect(s.left).toBeGreaterThanOrEqual(Math.max(...yLabels) - 0.5);

    const p = await box(pill);
    const curve = await box(card.locator('svg.payoff-svg-fg path[stroke="var(--c-sky)"][d^="M"]').first());
    expect(curve.top).toBeGreaterThanOrEqual(p.bottom);
    // Pill and stat box never stack.
    expect(s.top >= p.bottom || p.left >= s.right || p.right <= s.left).toBe(true);
  });
}
