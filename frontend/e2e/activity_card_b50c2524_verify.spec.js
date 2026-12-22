// Verifies UX changes shipped in commit b50c2524 (desktop only):
//   1. Orders /activity card has an account dropdown (.oc-act-acct) in its
//      header when more than 1 account is present — placeholder "All accounts",
//      computed min-width >= 176px (11rem).
//   2. Inline tab-row account dropdown (.lp-tabrow-acct) is ABSENT inside
//      the Activity card's LogPanel (hideInlineAccountFilter={true}).
//   3. ActivityLogModal (opened from a broker-popover account row) lands on the
//      Conn tab and lays out two columns at desktop width.
//
// The /orders activity card is the OrderBook list (no LogPanel tabs, single
// column). Its test asserts that current design; the two-column tab layout
// lives on /activity and in the modal (activity_column_divider.spec.js and
// the modal test below).

import { test, expect } from '@playwright/test';
import { loginAsAdmin } from './fixtures/auth.js';
import { mockOrderModalEnv } from './fixtures/groupA_orderModal.js';
import { mockBrokerHealthEnv, BROKER_ACCT } from './fixtures/brokerHealthMock.js';

// The header dropdown renders only when the loaded order rows span > 1 account
// (ActivityAccountSelect: availableAccounts.length > 1).
const TWO_ACCOUNT_ORDERS = [
  { account: 'ZG0790', symbol: 'NIFTY26DECFUT', exchange: 'NFO', side: 'BUY', quantity: 1, status: 'COMPLETE', order_id: 'B1', mode: 'paper' },
  { account: 'ZG0791', symbol: 'NIFTY26DECFUT', exchange: 'NFO', side: 'SELL', quantity: 1, status: 'COMPLETE', order_id: 'B2', mode: 'paper' },
];

test.describe('activity card — b50c2524 UX changes', () => {
  test.use({ viewport: { width: 1440, height: 900 } });

  test('header account dropdown present when multi-account; inline tabrow dropdown absent @desktop-only', async ({ page }) => {
    await loginAsAdmin(page);
    await mockOrderModalEnv(page);
    // Registered after the shared env, so this page route wins: two accounts' orders.
    await page.route(/\/api\/orders\/?(\?.*)?$/, (route) => route.fulfill({
      status: 200, contentType: 'application/json', body: JSON.stringify(TWO_ACCOUNT_ORDERS),
    }));
    await page.goto('/orders');

    const activityCard = page.locator('section.bucket-card-activity');
    await expect(activityCard, 'activity card renders').toBeVisible({ timeout: 20_000 });

    const headerDropdown = activityCard.locator('.bucket-header .oc-act-acct');
    await expect(headerDropdown, 'header account dropdown visible with 2 accounts').toBeVisible({ timeout: 15_000 });

    const triggerText = await headerDropdown
      .locator('.multiselect-trigger, .multiselect-control, [class*="trigger"]')
      .first()
      .textContent();
    expect(triggerText, 'dropdown placeholder reads "All accounts"').toContain('All accounts');

    const minWidth = await headerDropdown.evaluate((el) => parseFloat(getComputedStyle(el).minWidth));
    expect(minWidth, 'oc-act-acct min-width >= 176px (11rem)').toBeGreaterThanOrEqual(176);

    await expect(activityCard.locator('.lp-tabrow-acct'), '.lp-tabrow-acct must not exist (hideInlineAccountFilter=true)').toHaveCount(0);
  });

  test('/orders activity card is the OrderBook list: no log tabs, never multi-column @desktop-only', async ({ page }) => {
    await loginAsAdmin(page);
    await mockOrderModalEnv(page);
    await page.goto('/orders');

    const activityCard = page.locator('section.bucket-card-activity');
    await expect(activityCard, 'activity card renders').toBeVisible({ timeout: 20_000 });
    await expect(activityCard.locator('.log-panel'), 'OrderBook card mounts no LogPanel').toHaveCount(0);
    await expect(activityCard.locator('[role="tab"]:has-text("Agents")'), 'no Agents tab on the /orders card').toHaveCount(0);
    await expect(activityCard.locator('[role="tab"]:has-text("System")'), 'no System tab on the /orders card').toHaveCount(0);
    await expect(activityCard.locator('[role="tab"]:has-text("Conn")'), 'no Conn tab on the /orders card').toHaveCount(0);
    await expect(activityCard.locator('.lp-multicol'), 'OrderBook card never carries .lp-multicol').toHaveCount(0);
    await expect(activityCard.locator('.lp-tabrow-acct'), 'no inline tab-row account dropdown').toHaveCount(0);
  });

  test('ActivityLogModal opens on Conn tab from broker account row with 2-column layout @desktop-only', async ({ page }) => {
    await loginAsAdmin(page);
    await mockBrokerHealthEnv(page);
    await page.goto('/pulse');

    const chip = page.locator('button.broker-chip').first();
    await expect(chip, 'broker chip visible in navbar').toBeVisible({ timeout: 25_000 });

    // broker-chip-partial / broker-chip-down carry CSS animations; force:true bypasses
    // Playwright's "element not stable" check while still confirming it is interactive.
    await chip.click({ force: true });

    // The chip opens the BrokerHealthBadge popover; right-clicking an account
    // row (contextmenu / long-press) opens the Activity modal on the Conn tab.
    const brokerRow = page.locator('.ag-row').filter({ hasText: BROKER_ACCT }).first();
    await expect(brokerRow, 'broker popover shows the account row').toBeVisible({ timeout: 10_000 });
    await brokerRow.click({ button: 'right' });

    const overlay = page.locator('[role="dialog"][aria-label="Activity log"]');
    await expect(overlay, 'ActivityLogModal overlay appears').toBeVisible({ timeout: 8_000 });

    // Conn tab must be aria-selected="true" (openActivityModal('conn') seeds defaultTab).
    await expect(
      overlay.locator('[role="tab"][aria-selected="true"]:has-text("Conn")'),
      'Conn tab is aria-selected=true on open',
    ).toBeVisible({ timeout: 5_000 });

    const modalLogRows = overlay.locator('.log-panel.log-rows');
    await expect(modalLogRows, 'modal .log-panel.log-rows present').toBeVisible({ timeout: 5_000 });
    // The multicol flow is a CSS grid (column-count cannot work inside the
    // scrollable panel): the modal carries .lp-multicol and two grid tracks.
    await expect(modalLogRows, 'modal log rows carry .lp-multicol at 1440px').toHaveClass(/lp-multicol/);
    const tracks = await modalLogRows.evaluate((el) => getComputedStyle(el).gridTemplateColumns.split(' ').filter(Boolean).length);
    expect(tracks, 'ActivityLogModal log rows lay out as 2 grid tracks at 1440px').toBe(2);
  });
});
