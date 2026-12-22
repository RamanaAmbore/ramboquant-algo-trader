/**
 * Regression spec: per-leg basket pill account dropdown (commit 8b918943).
 *
 * The bug (pre-fix): `leg.account = v` in the onchange handler mutated the
 * each-block iteration variable directly, which Svelte 5 does not propagate
 * back through keyed `(leg.key)` bindings. The fix switches to
 * `updateLegByKey(leg.key, b => ({ ...b, account: v }))` — same map+spread
 * pattern already used for lots/limit inputs — so the select value sticks.
 *
 * This spec verifies the fix by:
 *  1. Adding 2 CE legs (both default to account A).
 *  2. Changing the second pill's <select> to account B via selectOption().
 *  3. Confirming inputValue() equals accountB before AND after a 1s wait
 *     (catches the revert that happened pre-fix).
 *  4. Submitting and checking the POST /api/orders/basket payload has 2 groups
 *     (one per account), and that the sticky basket result reports success.
 *
 * Dead API proxy: the two broker accounts, the chain ladder, the margin
 * answers and the basket POST are all mocked (chainEnv.js + the account
 * overrides below). The backend's own per-account grouping is covered by
 * backend tests; the AlgoOrder rows it creates are not asserted here.
 */

import { test, expect } from '@playwright/test';
import { loginAsAdmin } from './fixtures/auth.js';
import { mockChainEnv } from './fixtures/chainEnv.js';
import { TICKET_ACCT } from './fixtures/ticketEnv.js';

// Two loaded broker accounts so the per-leg account <Select> renders on each pill.
const ACCOUNT_A = TICKET_ACCT;
const ACCOUNT_B = 'ZG0791';

async function mockTwoAccounts(page) {
  await page.route(/\/api\/accounts\/?(\?.*)?$/, (route) => route.fulfill({
    status: 200, contentType: 'application/json',
    body: JSON.stringify({
      accounts: [ACCOUNT_A, ACCOUNT_B].map((a) => ({ account_id: a, display: a, country: 'IN' })),
      default_account: ACCOUNT_A, default_symbol: '',
    }),
  }));
  await page.route('**/api/admin/brokers**', (route) => route.fulfill({
    status: 200, contentType: 'application/json',
    body: JSON.stringify([ACCOUNT_A, ACCOUNT_B].map((a) => ({ account: a, broker: 'kite', loaded: true }))),
  }));
}

/** Basket POST: one response group per request group, one OK result per leg. */
async function mockBasketPost(page, captured) {
  await page.route('**/api/orders/basket', async (route) => {
    if (route.request().method() !== 'POST') return route.continue();
    const body = route.request().postDataJSON() || {};
    captured.payload = body;
    let n = 1000;
    const groups = (body.groups || []).map((g) => ({
      account: g.account,
      basket_id: `mock-basket-${g.account}`,
      results: (g.legs || []).map(() => ({ status: 'OPEN', order_id: String(n++) })),
    }));
    return route.fulfill({ status: 200, contentType: 'application/json', body: JSON.stringify({ groups }) });
  });
}

async function addCeLegAtIndex(page, idx) {
  const btns = page.locator('.chain-td-ce .chain-btn-buy');
  await expect(btns.first()).toBeVisible({ timeout: 15_000 });
  const total = await btns.count();
  await btns.nth(idx < total ? idx : total - 1).click();
}

// ── Spec ──────────────────────────────────────────────────────────────────────
test.describe.configure({ mode: 'serial' });
test.setTimeout(120_000);

test.describe('/orders — per-leg basket pill account dropdown (commit 8b918943)', () => {

  test('selectOption on pill-2 sticks and groups basket by account', async ({ page }) => {
    const captured = { payload: null };
    await mockChainEnv(page);
    await mockTwoAccounts(page);
    await mockBasketPost(page, captured);
    await loginAsAdmin(page);

    // Open /orders on NIFTY's Chain tab (the ladder is mocked).
    await page.goto('/orders', { waitUntil: 'domcontentloaded' });
    await expect(page.locator('.page-title-chip').first()).toBeVisible({ timeout: 15_000 });
    const symInput = page.locator('.ssi-input').first();
    await symInput.fill('NIFTY');
    await page.locator('.ssi-drop .ssi-row').first().click({ force: true });
    const chainTab = page.getByRole('tab', { name: /Chain/i }).first();
    await expect(chainTab).toBeEnabled({ timeout: 15_000 });
    await chainTab.click();
    await expect(page.locator('.chain-td-ce, .chain-btn-buy').first()).toBeVisible({ timeout: 15_000 });

    // Add 2 CE legs; both default to account A.
    await addCeLegAtIndex(page, 0);
    await expect(page.locator('.oes-basket-pill').first()).toBeVisible({ timeout: 8_000 });
    await addCeLegAtIndex(page, 1);

    const pills = page.locator('.oes-basket-pill');
    await expect(pills, 'basket should have 2 pills').toHaveCount(2);

    // Change pill-2's account (a Select per pill, rendered only with 2+ scoped accounts).
    const pillTriggers = page.locator('.oes-basket-pill-acct-wrap .rbq-select-trigger');
    await expect(pillTriggers, 'each pill renders an account select').toHaveCount(2);
    const pillLabel = (i) => pillTriggers.nth(i).locator('.rbq-select-label');
    const actualAccountA = (await pillLabel(0).textContent())?.trim() || '';
    expect(actualAccountA, 'pill-1 defaults to the first account').toBe(ACCOUNT_A);
    const actualAccountB = ACCOUNT_B;

    await pillTriggers.nth(1).click();
    await page.getByRole('option', { name: actualAccountB, exact: true }).click();

    // The value must stick immediately and after a 1s Svelte-reactivity window.
    await expect(pillLabel(1)).toHaveText(actualAccountB);
    await page.evaluate(() => new Promise((r) => setTimeout(r, 1000)));
    await expect(pillLabel(1), 'pill-2 account reverted after 1s').toHaveText(actualAccountB);

    // Fill both limit inputs and submit.
    const limitInputs = page.locator('.oes-basket-pill-limit');
    const limitCount = await limitInputs.count();
    expect(limitCount, 'one limit input per pill').toBe(2);
    for (let i = 0; i < limitCount; i++) {
      await limitInputs.nth(i).fill('1.00');
    }
    const submitBtn = page.locator('.oes-common-submit').last();
    await expect(submitBtn).toBeEnabled({ timeout: 3_000 });
    await submitBtn.click();

    const stickyOk = page.locator('.oes-sticky-result-ok');
    await expect(stickyOk, 'sticky result should appear with ok state after submit').toBeVisible({ timeout: 20_000 });

    // The POST carried one group per account, each account distinct and both present.
    await expect.poll(() => captured.payload?.groups?.length ?? 0).toBe(2);
    const capturedGroups = (captured.payload.groups || []).map((g) => g.account);
    expect(captured.payload.groups.map((g) => g.legs.length), 'one leg per account group').toEqual([1, 1]);
    expect(new Set(capturedGroups).size, `groups should have 2 DISTINCT accounts: ${JSON.stringify(capturedGroups)}`).toBe(2);
    expect(capturedGroups).toContain(actualAccountA);
    expect(capturedGroups).toContain(actualAccountB);
  });

});
