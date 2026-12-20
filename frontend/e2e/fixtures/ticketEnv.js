/**
 * Deterministic order-ticket environment for specs that need a ticket with a
 * resolved symbol, one routable account, a live-looking depth quote, a green
 * preflight and a non-idle execution mode — without depending on whatever the
 * shared dev backend currently holds (empty book, idle engine, 5 accounts and
 * no default, cold instrument cache...). Those dependencies are what used to
 * make ticket specs skip silently.
 *
 * The symbol comes from the URL (`/orders?symbol=…&exchange=NFO`), the near-
 * month NIFTY future (always listed on the real instrument master).
 */
import { expect } from '@playwright/test';
import { futSymbol } from './draftsMock.js';

export const TICKET_SYM = futSymbol('NIFTY');
export const TICKET_ACCT = 'ZG0790';

/** @param {import('@playwright/test').Page} page */
export async function mockTicketEnv(page) {
  await page.route(/\/api\/accounts\/?(\?.*)?$/, (route) => route.fulfill({
    status: 200, contentType: 'application/json',
    body: JSON.stringify({ accounts: [{ account_id: TICKET_ACCT, display: TICKET_ACCT, country: 'IN' }], default_account: TICKET_ACCT, default_symbol: '' }),
  }));
  await page.route(/\/api\/quote\/?\?/, (route) => route.fulfill({
    status: 200, contentType: 'application/json',
    body: JSON.stringify({
      ltp: 25100, bid: 25099.5, ask: 25100.5, tick_size: 0.05,
      depth_buy:  [{ price: 25099.5, quantity: 75, orders: 1 }],
      depth_sell: [{ price: 25100.5, quantity: 75, orders: 1 }],
      ohlc: { close: 25000 },
    }),
  }));
  await page.route('**/api/orders/preflight*', (route) => route.fulfill({
    status: 200, contentType: 'application/json',
    body: JSON.stringify({ ok: true, blockers: [], warnings: [] }),
  }));
  // GET-only mock: never mutates the shared backend's real mode.
  await page.route('**/api/admin/execution/mode', async (route) => {
    if (route.request().method() !== 'GET') { await route.continue(); return; }
    let body = {};
    try { body = { ...(await (await route.fetch()).json()) }; } catch (_) { /* envelope below */ }
    body.mode = 'paper';
    await route.fulfill({ status: 200, contentType: 'application/json', body: JSON.stringify(body) });
  });
}

/** Open /orders with the symbol pre-resolved; resolves once Submit renders. */
export async function openOrdersTicket(page, { mock = true } = {}) {
  if (mock) await mockTicketEnv(page);
  await page.goto(`/orders?symbol=${TICKET_SYM}&exchange=NFO`, { waitUntil: 'domcontentloaded' });
  const ticketTab = page.locator('[role="tab"]').filter({ hasText: /ticket/i }).first();
  await page.locator('.bucket-card-entry').first().waitFor({ state: 'visible', timeout: 45_000 });
  if (await ticketTab.isVisible({ timeout: 1_500 }).catch(() => false)) await ticketTab.click();
  const submit = page.locator('.oes-common-submit').first();
  await expect(submit).toBeVisible({ timeout: 45_000 });
  return submit;
}

/** Submit may open a LIVE-confirm overlay (after preflight resolves); click
 *  through it. Returns as soon as either the confirm appears (and is clicked)
 *  or the ticket POST has already gone out. */
export async function confirmIfPrompted(page, timeoutMs = 10_000) {
  const confirm = page.locator('button.ot-submit-live-btn');
  const posted = page.waitForRequest((r) => r.url().includes('/api/orders/ticket') && r.method() === 'POST', { timeout: timeoutMs }).then(() => 'posted', () => 'none');
  const shown  = confirm.waitFor({ state: 'visible', timeout: timeoutMs }).then(() => 'confirm', () => 'none');
  const first = await Promise.race([posted, shown]);
  if (first === 'confirm') await confirm.click();
}

/** Pick a side and make sure quantity is > 0 (a fresh ticket reports "Qty required"). */
export async function pickSideAndQty(page, side = 'BUY') {
  const pill = page.locator(side === 'BUY' ? 'button.ot-side-buy' : 'button.ot-side-sell').first();
  await expect(pill).toBeEnabled({ timeout: 15_000 });
  await pill.click();
  const input = page.locator('.ot-lots-row input').first();
  const v = Number((await input.inputValue().catch(() => '0')) || 0);
  if (!(v > 0)) await page.locator('.ot-lots-step').last().click();
}

/**
 * Click Submit, retrying while the cold instrument master has not yet resolved
 * the lot size (toast "Lot size unresolved — wait a moment and retry"), then
 * click through the LIVE-confirm overlay if one appears. Returns once the
 * ticket POST has been issued or the confirm has been clicked.
 */
export async function submitUntilSent(page, submitBtn, timeoutMs = 90_000) {
  const deadline = Date.now() + timeoutMs;
  const confirm = page.locator('button.ot-submit-live-btn');
  while (Date.now() < deadline) {
    const posted = page.waitForRequest((r) => r.url().includes('/api/orders/ticket') && r.method() === 'POST', { timeout: 4_000 }).then(() => 'posted', () => 'none');
    const shown  = confirm.waitFor({ state: 'visible', timeout: 4_000 }).then(() => 'confirm', () => 'none');
    await submitBtn.click({ force: true }).catch(() => {});
    const first = await Promise.race([posted, shown]);
    if (first === 'confirm') { await confirm.click(); return; }
    if (first === 'posted') return;
    await page.waitForTimeout(1_500);
  }
  throw new Error('submitUntilSent: ticket POST never issued (lot size / validation never resolved)');
}
