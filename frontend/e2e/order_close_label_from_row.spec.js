/**
 * Close-action ticket opened from a position row.
 *
 * Replaces the retired order_ticket_close_template spec's close-path coverage.
 * A long NIFTY future on the /pulse book is clicked; the ticket opens in close
 * mode, so its Submit label reads CLOSE/SELL (formatSubmitLabel: a long
 * position closed with SELL), and the posted order carries side SELL. Every
 * order POST is mocked; nothing reaches a broker.
 */
import { test, expect } from '@playwright/test';
import { loginAsAdmin } from './fixtures/auth.js';
import { mockPulseSurface } from './fixtures/pulseSurface.js';
import { mockTicketEnv } from './fixtures/ticketEnv.js';

test.describe('Close ticket opened from a position row', () => {
  test.use({ viewport: { width: 1400, height: 900 } });

  test('a long future row opens the close ticket: Submit reads CLOSE/SELL and the POST carries SELL', async ({ page }) => {
    await loginAsAdmin(page);
    await mockPulseSurface(page);
    await mockTicketEnv(page);
    const posts = [];
    await page.route('**/api/orders/ticket', async (route) => {
      if (route.request().method() !== 'POST') { await route.continue(); return; }
      posts.push(route.request().postDataJSON());
      await route.fulfill({ status: 200, contentType: 'application/json', body: JSON.stringify({ order_id: 'MOCK-CLOSE-1', mode: 'paper', status: 'OPEN' }) });
    });

    await page.goto('/pulse', { waitUntil: 'domcontentloaded' });
    const row = page.locator('.ag-row').filter({ hasText: 'NIFTY-30DEC26-FUT' }).first();
    await expect(row, 'the long NIFTY future row must render on the pulse book').toBeVisible({ timeout: 20_000 });
    await row.click();

    const modal = page.locator('.oes-modal').first();
    await expect(modal, 'a position-row click must open the ticket').toBeVisible({ timeout: 15_000 });
    const submit = modal.locator('.oes-common-submit').first();
    await expect(submit, 'close-mode Submit label for a long position closed with SELL').toHaveText('CLOSE/SELL', { timeout: 15_000 });
    await expect(submit, 'close ticket submit must be enabled once depth lands').toBeEnabled({ timeout: 15_000 });

    await submit.click();
    await expect.poll(() => posts.length, { message: 'the close must POST one ticket' }).toBe(1);
    expect(posts[0]?.side, 'a close of a long position posts SELL').toBe('SELL');
  });
});
