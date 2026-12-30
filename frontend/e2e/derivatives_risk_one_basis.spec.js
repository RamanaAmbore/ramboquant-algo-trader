/**
 * derivatives_risk_one_basis.spec.js (#187)
 *
 * EV / POP on /admin/derivatives are computed from the plotted curve on one spot
 * and the clock's fractional DTE; the overlay POP and the Risk & EV card agree,
 * neither echoes the response's own risk.pop / risk.ev, and past expiry both are
 * unknown. All APIs mocked.
 */
import { test, expect } from '@playwright/test';
import { loginAsAdmin } from './fixtures/auth.js';
import { mockDerivativesApi, defaultStrategy, blockLiveTicks, optionRow } from './fixtures/derivMock.js';

const strategy = () => ({
  ...defaultStrategy(),
  expiry: '2026-12-31', iv_proxy: 0.2, days_to_expiry: 30, net_cost: 1000,
  payoff: [-0.2, -0.021, -0.02, 0, 0.02, 0.021, 0.2].map((k) => ({
    spot: 25000 * (1 + k), today_value: 0, expiry_value: Math.abs(k) <= 0.02 ? 1000 : -1000 })),
  risk: { max_profit: 1000, max_loss: -1000, breakevens: [], pop: 0.111, ev: 777, ev_pct: 77.7, rr_ratio: 1 },
});

async function open(page, at) {
  await loginAsAdmin(page);
  await blockLiveTicks(page);
  await page.clock.setFixedTime(new Date(at));
  await mockDerivativesApi(page, { rows: [optionRow()], strategy: strategy() });
  await page.goto('/admin/derivatives?u=NIFTY', { waitUntil: 'domcontentloaded' });
  await expect(page.locator('.payoff-svg').first()).toBeVisible({ timeout: 60_000 });
}

const card = (page, label) => page.locator('.kv-pair', { has: page.locator('.kv-k', { hasText: label }) }).locator('.kv-v').first();

test('POP comes from the curve at the live DTE, the same figure on overlay and card', async ({ page }) => {
  await open(page, '2026-12-30T15:30:00+05:30');   // exactly 1 day left, not the response's 30
  const pop = card(page, /^POP/);
  // ±2% band, 1 day at 20% IV: about 94%. At 30 days it would be about 27%, the mock says 11.1%.
  await expect(pop).toHaveText(/^9[2-6](\.\d+)?%$/, { timeout: 30_000 });
  const overlayPop = page.locator('[data-testid="pd-row-pop"] .ps-v');
  await expect(overlayPop).toHaveText(/^9[2-6]%$/);
  await expect(card(page, /^EV/)).not.toContainText('777');
  await expect(card(page, /^EV/)).not.toHaveText('—');
});

test('past expiry, EV and POP are unknown rather than zero', async ({ page }) => {
  await open(page, '2026-12-31T16:00:00+05:30');
  await expect(card(page, /^POP/)).toHaveText('—', { timeout: 30_000 });
  await expect(card(page, /^EV/)).toHaveText('—');
});
