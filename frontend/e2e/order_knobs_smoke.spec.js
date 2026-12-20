/**
 * OrderKnobsRow smoke test — the Type / Product / Variety / Validity knobs
 * extracted from OrderTicket.svelte into OrderKnobsRow.svelte ($bindable).
 *
 * Every scenario opens the real ticket on /orders with the NIFTY near-month
 * future pre-resolved (fixtures/ticketEnv.js openOrdersTicket), so the knobs
 * are driven against a deterministic environment: no live book, no keyboard
 * shortcut racing the pulse grid's own click targets, no silent skips.
 *
 * Scenarios:
 * 1. /pulse mounts its grid (the ticket's host page still loads)
 * 2. Ticket opens with no page errors
 * 3. Knobs row renders Type / Product / Variety / Validity, no Exchange label
 * 4. Two-way binding: Type MARKET -> LIMIT updates the selector label
 * 5. Two-way binding: Product MIS -> NRML updates the selector label
 * 6. No Exchange selector anywhere on the ticket (exchange is the symbol's own)
 * 7. Submit control renders and is on-screen
 * 8. Variety lists AMO for a Kite account (default mocked account, broker
 *    not dhan/groww)
 *
 * Five quality dimensions:
 *   SSOT   — asserts the rendered selector labels, not component state
 *   Perf   — one page per test, no fixed sleeps
 *   Stale  — every assertion always runs; no test.skip, no early return
 *   Reuse  — loginAsAdmin + openOrdersTicket fixtures
 *   UX     — the option the operator clicks is the option that sticks
 */

import { test, expect } from '@playwright/test';
import { loginAsAdmin } from './fixtures/auth.js';
import { openOrdersTicket } from './fixtures/ticketEnv.js';

// Deterministic instrument universe for the /pulse smoke (scenario 1).
async function authOnce(page) {
  await loginAsAdmin(page);
  await page.route('**/api/instruments**', (route) => route.fulfill({
    status: 200, contentType: 'application/json',
    body: JSON.stringify({
      cycle_date: '2026-12-15', count: 3,
      items: [
        { s: 'RELIANCE', e: 'NSE', t: 'EQ', ls: 1, ts: 0.05 },
        { s: 'INFY', e: 'NSE', t: 'EQ', ls: 1, ts: 0.05 },
        { s: 'TCS', e: 'NSE', t: 'EQ', ls: 1, ts: 0.05 },
      ],
    }),
  }));
}

/** Open the knob's dropdown and click the named option; assert the label. */
async function pickOption(page, triggerId, optionLabel) {
  const trigger = page.locator(`#${triggerId}`).first();
  await expect(trigger).toBeEnabled({ timeout: 15_000 });
  await trigger.click();
  const option = page.getByRole('option', { name: optionLabel, exact: true }).first();
  await expect(option).toBeVisible({ timeout: 5_000 });
  await option.click();
  await expect(trigger.locator('.rbq-select-label')).toHaveText(optionLabel, { timeout: 5_000 });
}

test.describe('OrderKnobsRow smoke test', () => {
  test.beforeEach(async ({ page }) => {
    await authOnce(page);
  });

  test('1: /pulse page loads and grid visible', async ({ page }) => {
    await page.goto('/pulse', { waitUntil: 'domcontentloaded' });
    await expect(page.locator('.ag-theme-algo').first()).toBeVisible({ timeout: 15_000 });
  });

  test('2: order ticket opens without page errors', async ({ page }) => {
    const pageErrors = [];
    page.on('pageerror', (err) => pageErrors.push(err.message));
    await openOrdersTicket(page);
    await expect(page.locator('.ot-modal').first()).toBeVisible({ timeout: 15_000 });
    expect(pageErrors, `uncaught page errors: ${pageErrors.join(' | ')}`).toEqual([]);
  });

  test('3: knobs row renders Type/Product/Variety, Validity sits in the price row, no Exchange', async ({ page }) => {
    // Validity moved out of the knobs row into the price row (2026-09-30).
    await openOrdersTicket(page);
    const knobs = page.locator('.ot-row-knobs').first();
    await expect(knobs).toBeVisible({ timeout: 15_000 });
    for (const label of ['Type', 'Product', 'Variety']) {
      await expect(knobs.locator('label', { hasText: label }).first()).toBeVisible();
    }
    await expect(page.locator('.ot-knob-validity #ot-validity-sel')).toBeVisible();
    await expect(page.locator('.ot-row-knobs label:has-text("Exchange")')).toHaveCount(0);
  });

  test('4: two-way binding on Type (LIMIT -> MARKET)', async ({ page }) => {
    // An F&O future defaults to LIMIT (OrderTicket orderType default).
    await openOrdersTicket(page);
    const typeSel = page.locator('#ot-type-sel').first();
    await expect(typeSel.locator('.rbq-select-label')).toHaveText('LIMIT', { timeout: 15_000 });
    await pickOption(page, 'ot-type-sel', 'MARKET');
  });

  test('5: two-way binding on Product (NRML -> MIS)', async ({ page }) => {
    // An F&O future defaults to NRML (OrderTicket product default for non-equity).
    await openOrdersTicket(page);
    const productSel = page.locator('#ot-product-sel').first();
    await expect(productSel.locator('.rbq-select-label')).toHaveText('NRML', { timeout: 15_000 });
    await pickOption(page, 'ot-product-sel', 'MIS');
  });

  test('6: no Exchange selector on the ticket (exchange is the picked symbol\'s own)', async ({ page }) => {
    await openOrdersTicket(page);
    await expect(page.locator('#ot-exchange-sel')).toHaveCount(0);
    await expect(page.locator('.ot-row-knobs label:has-text("Exchange")')).toHaveCount(0);
  });

  test('7: submit control renders on-screen for the resolved symbol', async ({ page }) => {
    const submit = await openOrdersTicket(page);
    await expect(submit).toBeVisible({ timeout: 15_000 });
    await expect(page.locator('.ot-row-knobs').first()).toContainText('Type');
  });

  test('8: variety dropdown — AMO option present for default (Kite) account', async ({ page }) => {
    // Fix #5: AMO is hidden for Dhan/Groww accounts. The mocked account has no
    // broker_id (Kite default), so AMO must be offered. The Dhan/Groww hide is
    // covered by the Vitest unit test orderKnobsAmo.test.js.
    await openOrdersTicket(page);
    const trigger = page.locator('#ot-variety-sel').first();
    await expect(trigger).toBeEnabled({ timeout: 15_000 });
    await trigger.click();
    await expect(page.getByRole('option', { name: 'AMO', exact: true }).first()).toBeVisible({ timeout: 5_000 });
  });
});
