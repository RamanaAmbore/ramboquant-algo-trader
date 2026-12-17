import { test, expect } from '@playwright/test';

/**
 * Showcase page (/showcase, the algo About page) — the order-ticket / chase
 * feature card renders its current copy, tags and link, and every card renders
 * without console errors. Rewritten 2026-12 after the About refresh replaced
 * the old "Rich order entry context" and "Adaptive limit chasing" cards with
 * one "Order ticket, baskets, chase, draft and hedge" card. Every /api call is
 * mocked.
 */

const ORDER_CARD = 'Order ticket, baskets, chase, draft and hedge';

test.beforeEach(async ({ page }) => {
  await page.route('**/api/**', (r) =>
    r.fulfill({ status: 200, contentType: 'application/json', body: '{}' }));
  await page.goto('/showcase', { waitUntil: 'domcontentloaded' });
  // FOUC gate: .show-ready is set on mount.
  await page.waitForSelector('.show-ready', { timeout: 15000 });
});

test.describe('Showcase page — order ticket features', () => {
  test('displays the order ticket card with its current bullets and link', async ({ page }) => {
    const card = page.locator('.show-card').filter({ hasText: ORDER_CARD });
    await expect(card).toBeVisible();
    await expect(card).toContainText('F&O quantity is entered in lots');
    await expect(card).toContainText('Basket: legs across several accounts submit in parallel');
    await expect(card).toContainText('Target profit auto-attaches on fill');
    await expect(card).toContainText('Draft mode stages a position on the payoff chart');
    await expect(card).toContainText('The ticket header shows contract LTP, underlying spot, days to expiry, OI, volume, spread');

    const link = card.getByRole('link', { name: /Open Orders/ });
    await expect(link).toBeVisible();
    await expect(link).toHaveAttribute('href', '/orders');
  });

  test('displays the chase aggressiveness and kill-safety bullets', async ({ page }) => {
    const card = page.locator('.show-card').filter({ hasText: ORDER_CARD });
    await expect(card).toContainText('Chase aggressiveness Low / Med / High');
    await expect(card).toContainText('a rejected order aborts the chase instead of looping');
    await expect(card).toContainText('a kill never reports success for an unconfirmed cancel');
  });

  test('cards have the tag, title, body, bullets structure', async ({ page }) => {
    const card = page.locator('.show-card').filter({ hasText: ORDER_CARD });
    await expect(card.locator('.show-card-tag')).toHaveText('Trading');
    await expect(card.locator('.show-card-title')).toHaveText(ORDER_CARD);
    await expect(card.locator('.show-card-body')).toBeVisible();
    expect(await card.locator('.show-card-bullets li').count()).toBeGreaterThanOrEqual(5);
  });

  test('all feature cards render without console errors', async ({ page }) => {
    const consoleMessages: string[] = [];
    page.on('console', (msg) => {
      if (msg.type() !== 'error') return;
      const t = msg.text();
      if (/Failed to load resource|net::ERR|favicon|WebSocket connection|\/api\//i.test(t)) return;
      consoleMessages.push(t);
    });
    await page.reload({ waitUntil: 'domcontentloaded' });
    await page.waitForSelector('.show-ready', { timeout: 15000 });
    expect(consoleMessages).toEqual([]);
    // 14 feature cards + the "Built to be safe" card.
    await expect(page.locator('.show-card')).toHaveCount(15);
  });
});
