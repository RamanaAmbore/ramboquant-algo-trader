/**
 * account_order.spec.js — canonical account display-order assertions.
 *
 * Verifies four properties across UI surfaces, against a deterministic
 * mocked broker roster and order map (dead API proxy in the gate):
 *
 * 1. BrokerHealthBadge popup: DH6847 is the LAST entry.
 * 2. AccountMultiSelect dropdown: first entry is a Kite account (Z…),
 *    last entry is DH6847.
 * 3. PerformancePage first displayed account row is a Kite account (Z…).
 * 4. /admin/derivatives account dropdown: Kite account first, DH6847 last.
 *    (Regression: was using Array.from(accts).sort() — alphabetical order.)
 *
 * The PATCH-updates-order-map test writes the real display_order, so it
 * lives in account_order_patch.live.spec.js (excluded from the gate).
 *
 * Ordering rules (order map below):
 *   Kite (10, 20, …) → DH3747 (100) → Groww (200, 210, …)
 *   → other Dhan (500) → DH6847 (999)
 */

import { test, expect } from '@playwright/test';
import { loginAsAdmin } from './fixtures/auth.js';
import { positionsBody, optionRow, mockDerivativesApi } from './fixtures/derivMock.js';

const TIMEOUT = 30_000;

/** Canonical display order, mirrors backend/brokers display_order defaults. */
const ORDER_MAP = { ZG0790: 10, ZJ6294: 20, DH3747: 100, GR87DF: 200, DH6847: 999 };

/** Returns true when account_id looks like a Kite account (ZG/ZJ prefix). */
function isKiteAccount(id) {
  return /^Z[A-Z]\d{4}$/.test(id);
}

/**
 * Deterministic two-account roster: one Kite (ZG0790) and DH6847 (Dhan, last).
 * Order map is fed to the account-order store; the broker list and health
 * feed the navbar chip and BrokerHealthBadge popup.
 */
async function mockAccountOrderEnv(page) {
  const brokers = [
    { id: 1, account: 'ZG0790', broker_id: 'zerodha_kite', is_active: true, loaded: true, poll_priority: 'hot', has_api_secret: true, has_password: true, has_totp_token: true, has_access_token: false, extra_config: {}, priority: 10 },
    { id: 2, account: 'DH6847', broker_id: 'dhan', is_active: true, loaded: true, poll_priority: 'hot', has_api_secret: true, has_password: true, has_totp_token: true, has_access_token: false, extra_config: {}, priority: 999 },
  ];
  const health = {
    accounts: [
      { account: 'ZG0790', broker: 'kite', state: 'green', reason: 'connected', last_good_at: null, last_check_at: null, is_active_ticker: true, circuit_state: 'closed', consecutive_fail_count: 0, circuit_open_until: null, poll_priority: 'hot', auto_downgrade_enabled: false, auto_downgraded_at: null, auto_downgrade_reason: null },
      { account: 'DH6847', broker: 'dhan', state: 'green', reason: 'healthy', last_good_at: null, last_check_at: null, is_active_ticker: false, circuit_state: 'closed', consecutive_fail_count: 0, circuit_open_until: null, poll_priority: 'hot', auto_downgrade_enabled: false, auto_downgraded_at: null, auto_downgrade_reason: null },
    ],
    groww_entitlement_denied: {},
    primary_market_data_account: 'ZG0790',
    ticker_idle: false,
    ticker_idle_reason: '',
  };
  await page.route('**/api/admin/brokers**', (route) => route.fulfill({
    status: 200, contentType: 'application/json', body: JSON.stringify(brokers),
  }));
  await page.route('**/api/admin/broker-health**', (route) => route.fulfill({
    status: 200, contentType: 'application/json', body: JSON.stringify(health),
  }));
  // Registered LAST: Playwright matches the newest route first, and the broker
  // roster glob above also matches /api/admin/brokers/order.
  await page.route('**/api/admin/brokers/order', (route) => route.fulfill({
    status: 200, contentType: 'application/json', body: JSON.stringify(ORDER_MAP),
  }));
  await mockDerivativesApi(page, {
    rows: [
      optionRow({ account: 'ZG0790' }),
      optionRow({ symbol: 'NIFTY26DEC24000PE', account: 'DH6847', qty: -1, avgCost: 90, ltp: 80 }),
    ],
  });
  await page.route('**/api/market/status', (route) => route.fulfill({
    status: 200, contentType: 'application/json',
    body: JSON.stringify({ nse_open: true, mcx_open: true, any_open: true, is_holiday: false }),
  }));
}

// ─── tests ──────────────────────────────────────────────────────────────────

test.describe('Canonical account display order', () => {
  test.beforeEach(async ({ page }) => {
    page.setDefaultTimeout(TIMEOUT);
    await mockAccountOrderEnv(page);
    await loginAsAdmin(page);
  });

  // 1. BrokerHealthBadge popup — DH6847 last
  test('BrokerHealthBadge popup: DH6847 is last', async ({ page }) => {
    await page.goto('/dashboard', { waitUntil: 'domcontentloaded' });

    // The navbar chip renders once the broker roster resolves.
    const badge = page.locator('.broker-chip:visible').first();
    await expect(badge).toBeVisible({ timeout: 15_000 });
    await badge.click();

    const popup = page.getByRole('dialog', { name: 'Broker auth health' });
    await expect(popup).toBeVisible({ timeout: 8_000 });

    // Collect account IDs from the popup's ag-Grid account column in row order.
    const accountCells = popup.locator('.ag-row .ag-cell[col-id="account"]');
    await expect(accountCells).toHaveCount(2);
    const accountIds = (await accountCells.allTextContents()).map((t) => t.trim()).filter(Boolean);
    expect(accountIds.at(-1)).toBe('DH6847');
  });

  // 2. AccountMultiSelect dropdown: Kite first, DH6847 last
  test('AccountMultiSelect: Kite account first, DH6847 last', async ({ page }) => {
    await page.goto('/performance', { waitUntil: 'domcontentloaded' });

    const trigger = page.locator('.acct-multi .rbq-multi-trigger').first();
    await expect(trigger).toBeVisible({ timeout: 15_000 });
    await trigger.click();

    const options = page.locator('.rbq-multi-option');
    await expect.poll(() => options.count(), { timeout: 8_000 }).toBeGreaterThanOrEqual(2);
    const nonEmpty = (await options.allTextContents()).map((t) => t.trim()).filter(Boolean);

    expect(
      isKiteAccount(nonEmpty[0]),
      `Expected first AccountMultiSelect option to be a Kite account, got "${nonEmpty[0]}"`
    ).toBe(true);
    expect(nonEmpty.at(-1)).toBe('DH6847');
  });

  // 3. PerformancePage: first account row is a Kite account
  test('PerformancePage: first account row is a Kite account', async ({ page }, testInfo) => {
    // The mobile breakdown is condensed and has no account column, so this
    // assertion is desktop-only by design (project-level filter, as in
    // card_heading_consistency.spec.js); it is not a skip.
    if (testInfo.project.name !== 'chromium-desktop') return;
    await page.goto('/performance', { waitUntil: 'domcontentloaded' });

    // Account cells in the ag-Grid on /performance use .ag-col-acct.
    const acctCells = page.locator('.ag-row .ag-cell.ag-col-acct');
    await expect(acctCells.first()).toBeAttached({ timeout: 15_000 });
    const real = (await acctCells.allTextContents()).map((t) => t.trim()).filter((t) => t && t !== 'TOTAL');
    expect(real.length, 'at least one real account row').toBeGreaterThan(0);
    expect(
      isKiteAccount(real[0]),
      `Expected first PerformancePage account row to be a Kite account, got "${real[0]}"`
    ).toBe(true);
  });

  // 4. /admin/derivatives account dropdown: Kite first, DH6847 last
  //    Regression guard: was Array.from(accts).sort() (alphabetical).
  test('Derivatives page account dropdown: Kite first, DH6847 last', async ({ page }) => {
    await page.goto('/admin/derivatives', { waitUntil: 'domcontentloaded' });

    // Open the Account multi-select (label "Account", id "opt-acct").
    const trigger = page.locator('#opt-acct .rbq-multi-trigger, .opt-picker .rbq-multi-trigger').first();
    await expect(trigger).toBeVisible({ timeout: 15_000 });
    await trigger.click();

    const options = page.locator('.rbq-multi-option');
    await expect.poll(() => options.count(), { timeout: 8_000 }).toBeGreaterThanOrEqual(2);

    // Polled: the dropdown re-derives when the order map lands.
    await expect.poll(async () => {
      const nonEmpty = (await options.allTextContents()).map((t) => t.trim()).filter(Boolean);
      return { first: isKiteAccount(nonEmpty[0]), last: nonEmpty.at(-1) };
    }, {
      timeout: 15_000,
      message: 'derivatives account options must be Kite-first and DH6847-last',
    }).toEqual({ first: true, last: 'DH6847' });
  });
});
