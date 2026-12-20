/**
 * Verifies the Chases section visibility gate on /orders.
 *
 * The gate: `_showChases = openOrders > 0 || activeChases > 0 ||
 * draftOrders > 0 || pendingOrders > 0` (routes/(algo)/orders/+page.svelte).
 * The `<section class="bucket-card-chase">` is always mounted; visibility
 * is an inline `display: none` (`style:display={_showChases ? null : 'none'}`)
 * and ChaseCard gets `headless={!_showChases}`.
 *
 * Deterministic: /api/orders/ (order list), /api/orders/held/ and
 * /api/orders/chases/active are mocked per test, so the gate state is
 * known up-front. Two states are exercised:
 *   - idle:   no orders, no chases  -> section carries inline display:none
 *   - active: one OPEN order        -> section visible, Open chip reads 1
 *
 * Five quality dimensions:
 *   SSOT   — the Open chip count and the section's inline display agree.
 *   Perf   — no fixed sleeps; waits on the orders poll response.
 *   Stale  — status-strip selectors match OrderBook.svelte's .ob-sc markup.
 *   Reuse  — the same route mocks as orders_header_cleanup.spec.js.
 *   UX     — the Activity card (order book) remains present in both states.
 */

import { test, expect } from '@playwright/test';
import { loginAsAdmin } from './fixtures/auth.js';

const TIMEOUT = 30_000;

const OPEN_ORDER = {
  order_id: 'G3-TEST-OPEN-1', tradingsymbol: 'RELIANCE', exchange: 'NSE',
  transaction_type: 'BUY', order_type: 'LIMIT', product: 'CNC',
  quantity: 1, filled_quantity: 0, price: 1200, average_price: 0,
  status: 'OPEN', account: 'ZG0790', mode: 'paper',
  order_timestamp: new Date().toISOString(), placed_by: 'rambo',
};

/** Mocks the three orders-page feeds. `open` = rows served by GET /api/orders/. */
async function gotoOrders(page, { open }) {
  await loginAsAdmin(page);
  const json = (body) => ({ status: 200, contentType: 'application/json', body: JSON.stringify(body) });
  await page.route('**/api/orders/held/**', (route) => route.fulfill(json({ held: [] })));
  await page.route('**/api/orders/chases/active**', (route) => route.fulfill(json([])));
  await page.route('**/api/orders/**', (route) => {
    const url = route.request().url();
    if (url.includes('/orders/held/') || url.includes('/orders/chases/active')) return route.fallback();
    if (route.request().method() === 'GET') return route.fulfill(json({ rows: open ? [OPEN_ORDER] : [] }));
    return route.fallback();
  });
  const ordersPoll = page.waitForResponse((r) => r.url().includes('/api/orders/') && r.request().method() === 'GET');
  await page.goto('/orders', { waitUntil: 'domcontentloaded' });
  await page.waitForSelector('.ob-sc', { timeout: TIMEOUT });
  await ordersPoll;
}

const chaseSection = (page) => page.locator('section.bucket-card-chase');

async function openChipCount(page) {
  return page.evaluate(() => {
    for (const card of document.querySelectorAll('.ob-status-bar .ob-sc')) {
      if (card.querySelector('.ob-sc-l')?.textContent?.trim() === 'Open') {
        return parseInt(card.querySelector('.ob-sc-n')?.textContent?.trim() || '0', 10);
      }
    }
    return -1;
  });
}

test.describe('/orders — Chases section visibility gate', () => {
  test.setTimeout(90_000);

  test('status strip has 5 filter cards including Open', async ({ page }) => {
    await gotoOrders(page, { open: false });
    const cards = page.locator('.ob-status-bar .ob-sc');
    await expect(cards).toHaveCount(5);
    const labels = await cards.evaluateAll((els) =>
      els.map((el) => el.querySelector('.ob-sc-l')?.textContent?.trim() ?? ''),
    );
    expect(labels).toContain('Open');
  });

  test('exactly one chase section container exists, always mounted', async ({ page }) => {
    await gotoOrders(page, { open: false });
    await expect(chaseSection(page)).toHaveCount(1);
    await expect(page.locator('div[style*="display:none"]')).toHaveCount(0);
  });

  test('idle book: Open chip is 0 and the Chases section is hidden', async ({ page }) => {
    await gotoOrders(page, { open: false });
    expect(await openChipCount(page)).toBe(0);
    await expect(chaseSection(page)).toBeHidden();
    const style = (await chaseSection(page).getAttribute('style')) ?? '';
    expect(style.replace(/\s/g, '')).toContain('display:none');
  });

  test('open order: Open chip reads 1 and the Chases section is visible', async ({ page }) => {
    await gotoOrders(page, { open: true });
    expect(await openChipCount(page)).toBe(1);
    await expect(chaseSection(page)).toBeVisible();
    const style = (await chaseSection(page).getAttribute('style')) ?? '';
    expect(style.replace(/\s/g, '')).not.toContain('display:none');
  });

  test('Activity card hosts the Orders book (no tab strip; Orders is the only view)', async ({ page }) => {
    await gotoOrders(page, { open: false });
    const activity = page.locator('section.bucket-card-activity').first();
    await expect(activity).toBeVisible({ timeout: TIMEOUT });
    await expect(activity.locator('.ob-status-bar').first()).toBeVisible();
    await expect(page.locator('section.bucket-card-activity .algo-tab')).toHaveCount(0);
  });

  test('document order: chase region appears before Activity section', async ({ page }) => {
    await gotoOrders(page, { open: false });
    const following = await page.evaluate(() => {
      const chase = document.querySelector('section.bucket-card-chase');
      const activity = document.querySelector('section.bucket-card-activity');
      if (!chase || !activity) return null;
      return !!(chase.compareDocumentPosition(activity) & Node.DOCUMENT_POSITION_FOLLOWING);
    });
    expect(following, 'Both chase region and Activity section must be present, Activity after chase').toBe(true);
  });
});
