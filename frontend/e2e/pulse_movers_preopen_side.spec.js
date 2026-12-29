/**
 * #141: from 08:00 every winner/loser reads 0%. A name keeps the side the backend sends
 * (`direction`), so losers stay in the Losers bucket. Mocked movers, no live market.
 */

import { test, expect } from '@playwright/test';
import { loginAsAdmin } from './fixtures/auth.js';

const BASE = process.env.PLAYWRIGHT_BASE_URL || 'http://localhost:5174';
const TIMEOUT = 20_000;

const row = (tradingsymbol, direction) => ({
  tradingsymbol,
  exchange: 'NSE',
  last_price: 100,
  previous_close: 100,
  change_pct: 0,
  peak_pct: 5,
  sticky: false,
  is_animating: false,
  price_source: 'snapshot',
  direction,
});

test.describe('Movers before the open', () => {
  test.beforeEach(async ({ page }) => {
    await loginAsAdmin(page);
    await page.route('**/api/watchlist/movers*', (route) =>
      route.fulfill({
        status: 200,
        contentType: 'application/json',
        body: JSON.stringify({
          movers: [row('INFY', 'losers'), row('TCS', 'winners')],
          threshold_pct: 3,
          session_date: '2026-12-21',
          captured_at: null,
        }),
      }));
  });

  test('a loser at 0% stays in Losers', async ({ page }) => {
    test.setTimeout(60_000);
    await page.goto(`${BASE}/pulse`, { waitUntil: 'domcontentloaded', timeout: TIMEOUT });

    const losers = page.locator('.mp-bucket-losers').first();
    const winners = page.locator('.mp-bucket-winners').first();
    await expect(losers).toContainText('INFY', { timeout: TIMEOUT });
    await expect(winners).toContainText('TCS', { timeout: TIMEOUT });
    await expect(winners).not.toContainText('INFY');
    await expect(losers).not.toContainText('TCS');
  });
});
