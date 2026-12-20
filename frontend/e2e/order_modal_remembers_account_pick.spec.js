/**
 * order_modal_remembers_account_pick.spec.js
 *
 * Operator: "Order chain and ticket are not considering the account
 * number while placing orders. All orders are routed to only one kite
 * account."
 *
 * Root cause: PageHeaderActions.svelte's _effectiveAccount (used to
 * pre-select the account every time the global "+ Order" modal opens)
 * was a `$derived` over resolveAccount(), which reads localStorage
 * non-reactively, so the value froze at the first accounts-list load.
 *
 * This spec opens the header order modal, switches to a DIFFERENT
 * account via the picker, closes the modal, reopens it, and asserts the
 * picker pre-selects the NEWLY-chosen account.
 *
 * Fully mocked (2026-12-17): two accounts from `/api/accounts/`, pinned
 * market status, GET-only execution mode, no live dev.ramboq.com calls,
 * no fixed sleeps. Auth is the shared cached-token fixture.
 */
import { test, expect } from '@playwright/test';
import { loginAsAdmin } from './fixtures/auth.js';
import { mockMarketStatus } from './fixtures/marketStatus.js';
import { mockConsoleCliCatalog } from './fixtures/consoleCliCatalog.js';

const TIMEOUT = 20_000;
const DEFAULT_ACCT = 'ZG0790';
const OTHER_ACCT = 'ZG0791';

test('order modal remembers the operator\'s account pick across re-opens', async ({ page }) => {
  test.setTimeout(90_000);

  await mockMarketStatus(page);
  await page.route((url) => new URL(url).pathname === '/api/accounts/', (route) => {
    if (route.request().method() !== 'GET') return route.fallback();
    return route.fulfill({
      status: 200, contentType: 'application/json',
      body: JSON.stringify({
        accounts: [
          { account_id: DEFAULT_ACCT, display: DEFAULT_ACCT, country: 'IN' },
          { account_id: OTHER_ACCT, display: OTHER_ACCT, country: 'IN' },
        ],
        default_account: DEFAULT_ACCT,
        default_symbol: '',
      }),
    });
  });
  await page.route((url) => new URL(url).pathname === '/api/admin/execution/mode', (route) => {
    if (route.request().method() !== 'GET') return route.fallback();
    return route.fulfill({
      status: 200, contentType: 'application/json',
      body: JSON.stringify({ mode: 'paper', allowed_modes: ['paper'], branch: 'dev' }),
    });
  });
  await page.route('**/api/quotes/stream', (route) => route.abort());
  await mockConsoleCliCatalog(page);

  await loginAsAdmin(page);
  // /automation renders PageHeaderActions with the + Order button (/orders hides it).
  await page.goto('/automation?tab=console', { waitUntil: 'domcontentloaded' });

  const orderBtn = page.locator('button.pha-order').first();
  await expect(orderBtn).toBeVisible({ timeout: TIMEOUT });

  const picker = page.locator('.oes-account-pick .rbq-select-trigger').first();
  const pickedLabel = page.locator('.oes-account-pick .rbq-select-label').first();

  await orderBtn.click();
  await expect(picker).toBeVisible({ timeout: TIMEOUT });
  await expect(pickedLabel).toHaveText(DEFAULT_ACCT);

  await picker.click();
  await page.getByRole('option', { name: OTHER_ACCT }).click();
  await expect(pickedLabel).toHaveText(OTHER_ACCT);

  await page.locator('.oes-close').first().click();
  await expect(picker).toBeHidden({ timeout: TIMEOUT });

  await orderBtn.click();
  await expect(picker).toBeVisible({ timeout: TIMEOUT });
  await expect(pickedLabel).toHaveText(OTHER_ACCT);
});
