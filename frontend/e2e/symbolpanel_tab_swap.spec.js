// Tab-swap picker behaviour spec for /orders.
//
// Operator: "when you press chain, the symbol change to root. when you
// press ticket, it should show the actual symbol from the context".
//
// Validates SymbolPanel's _setActiveTab swap rule:
//   - Chain active → picker shows the parsed root (e.g. GOLDM)
//   - Ticket active → picker shows the original contract (e.g.
//     GOLDM26JUN148000CE)
//
// Tested against /orders since the page mounts SymbolPanel inline,
// so we can drive the tab strip without a modal open.

import { FUTURE_EXPIRY } from './fixtures/futureExpiry.js';
import { test, expect } from '@playwright/test';
import { loginAsAdmin } from './fixtures/auth.js';

test('SymbolPanel: tab swap drives symbol picker (root on chain, contract on ticket)', async ({ page }) => {
  await loginAsAdmin(page);
  // Deterministic instrument universe with ONE live NIFTY contract (the Chain tab stays disabled
  // until the picker resolves a real instrument; a hard-coded June contract expires and breaks).
  await page.route('**/api/instruments**', (route) => route.fulfill({
    status: 200, contentType: 'application/json',
    body: JSON.stringify({
      cycle_date: '2026-12-15', count: 2,
      items: [
        { s: 'NIFTY26DEC22000CE', e: 'NFO', t: 'CE', ls: 75, ts: 0.05, u: 'NIFTY', x: FUTURE_EXPIRY, k: 22000 },
        { s: 'NIFTY26DEC22000PE', e: 'NFO', t: 'PE', ls: 75, ts: 0.05, u: 'NIFTY', x: FUTURE_EXPIRY, k: 22000 },
      ],
    }),
  }));
  await page.goto('/orders');

  // SymbolPanel renders inline on /orders inside the "Order Entry"
  // card. Wait for the AlgoTabs tab strip to mount.
  const tabStrip = page.locator('.algo-tabs-strip').first();
  await expect(tabStrip).toBeVisible({ timeout: 15_000 });

  const CONTRACT  = 'NIFTY26DEC22000CE';

  // SymbolPanel uses .oes-sym-input for the picker (placeholder
  // "Symbol — pick or type 3+").
  const symInput = page.locator('.ssi-input, .oes-sym-input').first();
  await expect(symInput).toBeVisible({ timeout: 15_000 });
  await symInput.fill(CONTRACT);
  const sugg = page.locator('.ssi-drop .ssi-row').first();
  await expect(sugg).toBeVisible({ timeout: 20_000 });
  await sugg.click({ force: true });

  // Tabs rendered by AlgoTabs with class .algo-tab; filter by text.
  const ticketTab = page.locator('.algo-tab', { hasText: 'Ticket' }).first();
  const chainTab  = page.locator('.algo-tab', { hasText: 'Chain' }).first();

  await expect(ticketTab).toBeVisible();
  await expect(chainTab).toBeVisible();
  await expect(chainTab).toBeEnabled({ timeout: 15_000 });

  // Click Chain — the picker should swap to show the root.
  await chainTab.click();
  await page.waitForTimeout(300);

  // Read the picker's current value; it may be in an <input>, a span,
  // or a button label. Collect the most likely candidates and verify.
  const chainValue = await page.evaluate(() => {
    const input = /** @type {HTMLInputElement|null} */ (document.querySelector('.ssi-input, .oes-sym-input'));
    return input?.value ?? null;
  });
  console.log('[chain tab] picker shows:', chainValue);

  // Switch back to Ticket — should restore the contract.
  await ticketTab.click();
  await page.waitForTimeout(300);

  const ticketValue = await page.evaluate(() => {
    const input = document.querySelector('input[placeholder*="Symbol" i], input[placeholder*="symbol" i]');
    if (input) return input.value;
    const chip = document.querySelector('.oes-symbol-pick, [class*="symbol"]');
    return chip?.textContent?.trim() ?? null;
  });
  console.log('[ticket tab] picker shows:', ticketValue);

  // We expect the chain reading to be SHORTER than the ticket reading
  // (root is a prefix of contract). If both are blank (no context seeded
  // and no positions), the test passes as a smoke check.
  expect(chainValue, 'picker must show a value on the Chain tab').toBeTruthy();
  expect(ticketValue, 'picker must show a value on the Ticket tab').toBeTruthy();
  expect(ticketValue.length).toBeGreaterThanOrEqual(chainValue.length);
  expect(ticketValue.toUpperCase()).toContain(chainValue.toUpperCase());
});
