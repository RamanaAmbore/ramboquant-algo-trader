/**
 * order_ticket_idempotency_key.spec.js
 *
 * GAP-23 / GAP-75 (tracking issue 25): the ticket must send a client-generated
 * `X-Idempotency-Key` so a double click cannot place two orders. Opens /orders
 * with every API mocked, double-clicks Submit and asserts that every ticket
 * POST carries a header-safe key and that duplicates share the same key.
 */

import { test, expect } from '@playwright/test';
import { loginAsAdmin } from './fixtures/auth.js';

const BASE = process.env.PLAYWRIGHT_BASE_URL || 'http://localhost:5174';

async function mockPaperMode(page) {
  await page.route('**/api/admin/execution/mode', async (route) => {
    if (route.request().method() === 'GET') {
      await route.fulfill({
        status: 200,
        contentType: 'application/json',
        body: JSON.stringify({
          mode: 'paper',
          branch: 'dev',
          allowed_modes: ['idle', 'sim', 'replay', 'paper', 'shadow'],
        }),
      });
    } else {
      await route.continue();
    }
  });
}

/**
 * Open /orders (optionally with a stale ?exchange= query param), pick
 * `searchTerm` from the symbol search suggestions, set order type to
 * MARKET (avoids the limit-price validation gate / depth-poll delay),
 * flip side to BUY, and submit. Returns the intercepted
 * /api/orders/ticket POST body.
 */
async function placeViaSearch(page, { urlExchange = '', searchTerm, onTicket }) {
  let capturedBody = null;
  await page.route('**/api/orders/ticket', async (route) => {
    capturedBody = route.request().postDataJSON();
    onTicket && onTicket(route.request().headers());
    await route.fulfill({
      status: 200,
      contentType: 'application/json',
      body: JSON.stringify({ order_id: '12345', mode: 'paper', status: 'COMPLETE', detail: 'ok' }),
    });
  });
  await mockPaperMode(page);
  // One routable account so Submit is enabled and the ticket POST fires.
  await page.route('**/api/accounts**', (route) => route.fulfill({
    status: 200, contentType: 'application/json',
    body: JSON.stringify({ accounts: [{ account_id: 'MOCK01', display: 'MOCK01', country: 'IN' }],
      default_account: 'MOCK01', default_symbol: 'RELIANCE' }),
  }));
  // Submit runs a preflight first; unmocked it fell through to the proxied backend and the POST never fired.
  await page.route('**/api/orders/preflight', (route) => route.fulfill({
    status: 200, contentType: 'application/json', body: JSON.stringify({ ok: true, blocked: [] }),
  }));
  // Deterministic instrument master: the search/exchange resolution reads
  // /api/instruments, which is empty/unavailable in a bare local run.
  const _exp = new Date(Date.now() + 25 * 86_400_000).toISOString().slice(0, 10);
  const _items = [
    { s: 'NIFTY26OCTFUT', e: 'NFO', t: 'FUT', ls: 75, ts: 0.05, u: 'NIFTY', x: _exp, k: 0 },
    { s: 'CRUDEOIL26NOVFUT', e: 'MCX', t: 'FUT', ls: 100, ts: 1, u: 'CRUDEOIL', x: _exp, k: 0 },
  ];
  await page.route('**/api/instruments**', (route) => route.fulfill({
    status: 200, contentType: 'application/json',
    body: JSON.stringify({ cycle_date: new Date().toISOString().slice(0, 10), count: _items.length, items: _items }),
  }));
  await loginAsAdmin(page);

  const url = urlExchange ? `${BASE}/orders?exchange=${urlExchange}` : `${BASE}/orders`;
  await page.goto(url, { waitUntil: 'domcontentloaded', timeout: 30_000 });

  const symInput = page.locator('.ssi-input').first();
  await expect(symInput).toBeVisible({ timeout: 15_000 });
  await symInput.fill(searchTerm);
  const sugg = page.locator('.ssi-drop .ssi-row').first();
  await expect(sugg).toBeVisible({ timeout: 10_000 });
  await sugg.click({ force: true });
  await expect(page.locator('.ssi-drop .ssi-row')).toHaveCount(0);

  // MARKET type avoids the "limit price required" validation gate.
  const typeTrigger = page.locator('[aria-label="Order type"]').first();
  await typeTrigger.click();
  const marketOpt = page.locator('.rbq-select-option-label').filter({ hasText: /^MARKET$/ }).first();
  await marketOpt.click();
  await expect(typeTrigger).toContainText('MARKET');

  const buyPill = page.locator('button.ot-side-buy').first();
  if (await buyPill.count() > 0 && await buyPill.isEnabled().catch(() => false)) {
    await buyPill.click();
  }

  const submitBtn = page.locator('.oes-common-submit, .ot-submit').first();
  await expect(submitBtn).toBeVisible({ timeout: 8_000 });
  await expect(submitBtn, 'ticket form complete (instruments + mode are mocked)').toBeEnabled({ timeout: 8_000 });
  await submitBtn.dblclick();
  await expect.poll(() => capturedBody, { timeout: 10_000 }).not.toBeNull();
  return capturedBody;
}

test.describe('Order Ticket idempotency key (GAP-23/75)', () => {
  test('double-click Submit: every ticket POST carries one shared X-Idempotency-Key', async ({ page }) => {
    const seen = [];
    await placeViaSearch(page, { searchTerm: 'NIFTY26OCTFUT', onTicket: (h) => seen.push(h['x-idempotency-key']) });
    await expect.poll(() => seen.length, { timeout: 10_000 }).toBeGreaterThan(0);
    for (const k of seen) expect(k).toMatch(/^[A-Za-z0-9_-]{8,64}$/);
    expect(new Set(seen).size, 'duplicates of one intent must share a key').toBe(1);
  });
});
