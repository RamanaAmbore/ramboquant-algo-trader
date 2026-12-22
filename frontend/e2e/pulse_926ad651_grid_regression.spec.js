/**
 * /pulse grid DOM regression (926ad651), on the mocked surface.
 *
 * The six-grid layout (.mp-grids6 with separate Pinned and Watchlist cards) was
 * consolidated: Pinned and Watchlist now share ONE tabbed card (.mp-bucket-pinwatch),
 * so the page has five bucket cards. The old card-level collapse control (.is-collapsed)
 * was retired; the card control that replaced it is the fullscreen toggle from
 * CardHeader/CardControls. This spec checks the five cards, their mounted ag-Grids,
 * the data they show, and the fullscreen toggle on the Gainers card.
 *
 * Rewritten 2026-12-23 from a live dev run (hardcoded host, fixed waits, a skipped
 * collapse step) to mockPulseSurface, with real assertions in every step.
 */

import { test, expect } from '@playwright/test';
import { loginAsAdmin } from './fixtures/auth.js';
import { mockPulseSurface, DEFAULT_MOVERS } from './fixtures/pulseSurface.js';

const CARDS = ['mp-bucket-pinwatch', 'mp-bucket-winners', 'mp-bucket-losers', 'mp-bucket-holdings', 'mp-bucket-positions'];

/** One CNC equity holding, so the Holdings card has a row (the default holdings mock is empty). */
const HOLDING = {
  tradingsymbol: 'RELIANCE', symbol: 'RELIANCE', account: 'ZG0790', exchange: 'NSE', product: 'CNC',
  quantity: 10, average_price: 2800, last_price: 3300, close_price: 3200, pnl: 5000,
  day_change_val: 1000, day_change_percentage: 3.13,
};

/** Route /api/holdings to the one holding above (registered after the surface, so it wins). */
async function mockHoldings(page) {
  await page.route('**/api/holdings**', (route) => route.fulfill({
    status: 200, contentType: 'application/json',
    body: JSON.stringify({ rows: [HOLDING], summary: [], refreshed_at: new Date().toISOString(), source: 'snapshot', as_of: null }),
  }));
}

test.describe('/pulse — 926ad651 grid-card DOM regression', () => {
  test('all five pulse cards in DOM, ag-Grid mounted, data loads', async ({ page }) => {
    await loginAsAdmin(page);
    await mockPulseSurface(page, { movers: DEFAULT_MOVERS });
    await mockHoldings(page);
    await page.goto('/pulse', { waitUntil: 'domcontentloaded' });

    for (const card of CARDS) {
      const section = page.locator(`.${card}`).first();
      await expect(section, `${card} card must render`).toBeVisible({ timeout: 20_000 });
      await expect(section.locator('.ag-root-wrapper').first(), `${card} must mount an ag-Grid`).toBeAttached();
    }

    // Data: the movers feed the Gainers and Losers cards; the book feeds Positions and Holdings.
    await expect(page.locator('.mp-bucket-winners .ag-center-cols-container .ag-row').first(), 'Gainers rows').toBeVisible({ timeout: 20_000 });
    await expect(page.locator('.mp-bucket-losers .ag-center-cols-container .ag-row').first(), 'Losers rows').toBeVisible({ timeout: 20_000 });
    await expect(page.locator('.mp-bucket-positions .ag-center-cols-container .ag-row').first(), 'Positions rows').toBeVisible({ timeout: 20_000 });
    await expect(page.locator('.mp-bucket-holdings .ag-center-cols-container .ag-row').first(), 'Holdings rows').toBeVisible({ timeout: 20_000 });
  });

  test('the Gainers card fullscreen toggle expands the card and restores it', async ({ page }) => {
    await loginAsAdmin(page);
    // CardHeader offers fullscreen only when the card's content overflows (detectOverflow),
    // so the fixture carries enough winners to overflow the Gainers card.
    const manyWinners = Array.from({ length: 30 }, (_, i) => ({
      tradingsymbol: `STK${String(i).padStart(2, '0')}`, exchange: 'NSE', last_price: 100 + i,
      previous_close: 100, change_pct: 1 + i / 10, peak_pct: 1 + i / 10, sticky: false,
    }));
    await mockPulseSurface(page, { movers: manyWinners });
    await page.goto('/pulse', { waitUntil: 'domcontentloaded' });

    const gainers = page.locator('.mp-bucket-winners').first();
    await expect(gainers).toBeVisible({ timeout: 20_000 });
    await expect(gainers, 'the card starts at its default size').not.toHaveClass(/fs-card-on/);

    const expand = gainers.getByRole('button', { name: /Expand Gainers to fullscreen/ });
    await expect(expand, 'the Gainers card must expose a fullscreen control').toBeVisible({ timeout: 10_000 });
    await expand.click();
    await expect(gainers, 'fullscreen must mark the card').toHaveClass(/fs-card-on/);

    const restore = gainers.getByRole('button', { name: /Restore Gainers to default size/ });
    await expect(restore, 'the fullscreen Gainers card must expose a restore control').toBeVisible({ timeout: 10_000 });
    await restore.click();
    await expect(gainers, 'restore must clear the fullscreen mark').not.toHaveClass(/fs-card-on/);
  });
});
