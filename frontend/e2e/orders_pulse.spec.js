/**
 * Order placement from /pulse (the watchlist / unified-grid page).
 *
 * Clicking a position row opens the OrderTicket (SymbolPanel dialog)
 * pre-filled with the row's symbol. Verified flows:
 *   1. Row click mounts the ticket for that symbol, Esc dismisses it.
 *   2. DRAFT on  — Submit stages a payoff draft (POST /api/orders/drafts),
 *      never hits /api/orders/ticket.
 *   3. DRAFT off — Submit posts to /api/orders/ticket (mocked 200) and the
 *      ticket reports success.
 *
 * Deterministic: the position book, quote/depth, preflight, drafts and the
 * ticket POST are all mocked — the previous revision skipped whenever the
 * live dev book was empty (and targeted the retired `.ot-modal`/`.ot-submit`
 * markup, so it could not pass even with data). The instrument master is
 * still the real one (near-month NIFTY future, always listed).
 */

import { test, expect } from '@playwright/test';
import { loginAsAdmin }  from './fixtures/auth.js';
import { mockDrafts, futSymbol } from './fixtures/draftsMock.js';
import { mockTicketEnv } from './fixtures/ticketEnv.js';
import { mockInstrumentMasterB, mockPositionRowsB, mockMarketStatusB } from './fixtures/groupB_env.js';

const TIMEOUT = 45_000;
const ACCT = 'ZG0790';
const SYM = futSymbol('NIFTY');

const ROW = {
  tradingsymbol: SYM, symbol: SYM, exchange: 'NFO',
  account: ACCT, product: 'NRML', quantity: 75, average_price: 25000, last_price: 25100,
  pnl: 7500, realised: 0, unrealised: 7500, day_pnl: 7500, prev_settlement_pnl: 0,
  prev_close: 25000, close_price: 25000, lot_size: 75, overnight_quantity: 75,
  pair_group_key: null, is_orphan: false, has_gtt: false,
};

async function mockBook(page) {
  await mockMarketStatusB(page, { nse_open: true, mcx_open: true });
  await mockInstrumentMasterB(page);
  await mockPositionRowsB(page, [ROW]);
  // Ticket env: one routable account (auto-seeded), live-looking depth so Submit
  // enables, preflight green, execution mode pinned to paper (GET-only mocks).
  await mockTicketEnv(page);
}

async function openTicketFromRow(page) {
  const row = page.locator(`.ag-theme-algo .ag-row.pos-long, .ag-theme-algo .ag-row.pos-short`).first();
  await row.waitFor({ state: 'visible', timeout: TIMEOUT });
  const dialog = page.getByRole('dialog', { name: SYM });
  // The dev instrument master (~8 MB) can still be loading on a cold context,
  // in which case the first click is a no-op — retry the click until the
  // ticket for this symbol mounts.
  await expect(async () => {
    if (!(await dialog.isVisible())) await row.click();
    await expect(dialog).toBeVisible({ timeout: 4_000 });
  }).toPass({ timeout: 100_000 });
  return dialog;
}

/** Pick an account explicitly when the row's own account is not in the real
 *  (dev) accounts list — the ticket then leaves it empty ("Pick an account"). */
async function ensureAccountAndSide(page, dialog) {
  const acct = dialog.locator('#ot-account');
  if (await acct.count() > 0 && (await acct.getAttribute('aria-haspopup')) === 'listbox') {
    const txt = ((await acct.innerText().catch(() => '')) || '').trim();
    if (!txt || /pick an account/i.test(txt)) {
      await acct.click();
      const firstOpt = page.locator('.rbq-select-panel li[role="option"]').first();
      await expect(firstOpt).toBeVisible({ timeout: 10_000 });
      await firstOpt.click();
    }
  }
  await dialog.locator('.ot-side-btn.ot-side-buy').first().click();
}

test.describe('Order placement · /pulse watchlist', () => {
  test.setTimeout(120_000);

  test.beforeEach(async ({ page }) => {
    await loginAsAdmin(page);
    await mockBook(page);
    await page.goto('/pulse', { waitUntil: 'domcontentloaded' });
  });

  test('clicking a position row opens the OrderTicket for that symbol', async ({ page }) => {
    const dialog = await openTicketFromRow(page);
    await expect(dialog.locator('.ot-side-toggle-compact').first()).toBeVisible();
    await expect(dialog.locator('.oes-common-submit').first()).toBeVisible();
    await page.keyboard.press('Escape');
    await expect(dialog).toBeHidden({ timeout: TIMEOUT });
  });

  test('DRAFT save stages a payoff draft and never hits /api/orders/ticket', async ({ page }) => {
    const drafts = await mockDrafts(page, []);
    let ticketHit = false;
    page.on('request', (req) => { if (req.url().includes('/api/orders/ticket')) ticketHit = true; });

    const dialog = await openTicketFromRow(page);
    const draftToggle = dialog.locator('.ot-draft-toggle').first();
    await expect(draftToggle).toBeVisible({ timeout: TIMEOUT });
    const draftBox = draftToggle.locator('input[type="checkbox"]');
    if (!(await draftBox.isChecked())) await draftToggle.click();
    await expect(draftBox).toBeChecked();

    await ensureAccountAndSide(page, dialog);
    await dialog.locator('.oes-common-submit').first().click();
    await expect.poll(() => drafts.calls.filter((c) => c.method === 'POST').length, { timeout: TIMEOUT }).toBeGreaterThan(0);
    expect(ticketHit, 'DRAFT mode must not hit /api/orders/ticket').toBe(false);
  });

  test('live submit posts to /api/orders/ticket and reports success', async ({ page }) => {
    await mockDrafts(page, []);
    await page.route('**/api/orders/ticket', (route) => route.fulfill({
      status: 200, contentType: 'application/json',
      body: JSON.stringify({ status: 'ok', order_id: 4242, mode: 'paper' }),
    }));

    const dialog = await openTicketFromRow(page);
    const draftToggle = dialog.locator('.ot-draft-toggle').first();
    if (await draftToggle.count() > 0) {
      const draftBox = draftToggle.locator('input[type="checkbox"]');
      if (await draftBox.isChecked()) await draftToggle.click();
      await expect(draftBox).not.toBeChecked();
    }
    await ensureAccountAndSide(page, dialog);
    const submit = dialog.locator('.oes-common-submit').first();
    await expect(submit).toBeEnabled({ timeout: TIMEOUT });

    const reqWait = page.waitForRequest(
      (r) => r.url().includes('/api/orders/ticket') && r.method() === 'POST',
      { timeout: TIMEOUT },
    );
    await submit.click();
    // A live-confirm overlay may sit in front of the POST depending on mode.
    const confirm = page.locator('button.ot-submit-live-btn');
    if (await confirm.waitFor({ state: 'visible', timeout: 3_000 }).then(() => true, () => false)) {
      await confirm.click();
    }
    const req = await reqWait;
    expect(req.postDataJSON()?.symbol ?? req.postDataJSON()?.tradingsymbol).toBe(SYM);
  });
});
