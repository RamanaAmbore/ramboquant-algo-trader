/**
 * Close-action ticket opened from a position row.
 *
 * Replaces the close-path coverage lost with order_ticket_close_template.spec.js.
 * A position-row click on the mocked /pulse book opens the ticket in close mode.
 * Submit reads CLOSE/<side> (formatSubmitLabel: close a long with SELL, close a
 * short with BUY), and the mocked ticket POST carries that same side. Runs on
 * both projects at their own viewports. Every order POST is mocked.
 */
import { test, expect } from '@playwright/test';
import { loginAsAdmin } from './fixtures/auth.js';
import { mockPulseSurface } from './fixtures/pulseSurface.js';
import { mockTicketEnv } from './fixtures/ticketEnv.js';
import { PULSE_BOOK } from './fixtures/pulseEnv.js';

const FUT_SYMBOL = 'NIFTY26DECFUT';
const FUT_LABEL = 'NIFTY-30DEC26-FUT';

/** The NIFTY future row from the shared book, with its quantity overridden. */
function futRow(quantity) {
  const base = PULSE_BOOK.find((r) => r.tradingsymbol === FUT_SYMBOL);
  return { ...base, quantity, pnl: 0, unrealised: 0 };
}

/** Open the ticket from the position row and return the captured order posts. */
async function openCloseFromRow(page, rows) {
  await loginAsAdmin(page);
  await mockPulseSurface(page, { rows });
  await mockTicketEnv(page);
  const posts = [];
  await page.route('**/api/orders/ticket', async (route) => {
    if (route.request().method() !== 'POST') { await route.continue(); return; }
    posts.push(route.request().postDataJSON());
    await route.fulfill({ status: 200, contentType: 'application/json', body: JSON.stringify({ order_id: 'MOCK-CLOSE-1', mode: 'paper', status: 'OPEN' }) });
  });

  await page.goto('/pulse', { waitUntil: 'domcontentloaded' });
  const row = page.locator('.ag-row').filter({ hasText: FUT_LABEL }).first();
  await expect(row, 'the NIFTY future row must render on the pulse book').toBeVisible({ timeout: 20_000 });
  await row.click();

  const modal = page.locator('.oes-modal').first();
  await expect(modal, 'a position-row click must open the ticket').toBeVisible({ timeout: 15_000 });
  return { modal, posts };
}

test.describe('Close ticket opened from a position row', () => {
  test('a long future row opens the close ticket: Submit reads CLOSE/SELL and the POST carries SELL', async ({ page }) => {
    const { modal, posts } = await openCloseFromRow(page, [futRow(50)]);
    const submit = modal.locator('.oes-common-submit').first();
    await expect(submit, 'close-mode Submit label for a long closed with SELL').toHaveText('CLOSE/SELL', { timeout: 15_000 });
    await expect(submit, 'close ticket submit must be enabled once depth lands').toBeEnabled({ timeout: 15_000 });

    await submit.click();
    await expect.poll(() => posts.length, { message: 'the close must POST one ticket' }).toBe(1);
    expect(posts[0]?.side, 'a close of a long position posts SELL').toBe('SELL');
  });

  test('a short future row opens the close ticket: Submit reads CLOSE/BUY and the POST carries BUY', async ({ page }) => {
    const { modal, posts } = await openCloseFromRow(page, [futRow(-50)]);
    const submit = modal.locator('.oes-common-submit').first();
    await expect(submit, 'close-mode Submit label for a short closed with BUY').toHaveText('CLOSE/BUY', { timeout: 15_000 });
    await expect(submit, 'close ticket submit must be enabled once depth lands').toBeEnabled({ timeout: 15_000 });

    await submit.click();
    await expect.poll(() => posts.length, { message: 'the close must POST one ticket' }).toBe(1);
    expect(posts[0]?.side, 'a close of a short position posts BUY').toBe('BUY');
  });
});
