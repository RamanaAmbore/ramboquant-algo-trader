// Verifies UX changes shipped in commit b50c2524 against the CURRENT surfaces
// (all APIs mocked; no live dev backend):
//   1. Orders /orders activity card has an account dropdown in its header
//      when more than 1 account is present (placeholder "All accounts",
//      computed min-width >= 176px / 11rem), and the inline tab-row dropdown
//      (.lp-tabrow-acct) is ABSENT.
//   2. Agents / System / Conn tabs render 2-column layout at desktop width;
//      collapse to 1 column at <= 900px viewport. The tabbed LogPanel now lives
//      on the /activity page and in ActivityLogModal (the /orders card became the
//      tab-less Order Book).
//   3. ActivityLogModal (opened with the `h` hotkey — the navbar broker chip now opens
//      the broker-health popup instead) shows the same 2-column layout on its Conn tab.
//
// 2-column layout is a CSS grid now (`.lp-multicol`: display:grid, two tracks; the
// old CSS `column-count` was replaced), collapsing to `display:block` at <= 900px.
//
//   npx playwright test e2e/activity_card_b50c2524_verify.spec.js --workers=1

import { test, expect } from '@playwright/test';
import { loginAsAdmin } from './fixtures/auth.js';
import { mockTwoAccountOrders } from './fixtures/activityAccountsMock.js';

/** Computed layout of a `.log-panel.log-rows` element: grid track count + display. */
const layoutOf = (el) => {
  const cs = getComputedStyle(el);
  return { display: cs.display, tracks: cs.display === 'grid' ? cs.gridTemplateColumns.trim().split(/\s+/).length : 0 };
};

/** IST wall-clock "now" in the format OrderBook's session filter parses. */
function nowIst() {
  return new Date(Date.now() + 5.5 * 3600_000).toISOString().slice(0, 19).replace('T', ' ');
}

/** Two accounts so the account dropdown's `> 1 account` condition is met. */
async function mockTwoAccountOrders(page) {
  const rows = ['ZG0790', 'ZG0791'].map((account, i) => ({
    order_id: `26010100001234${i}`, tradingsymbol: 'NIFTY26DEC25000CE', exchange: 'NFO',
    transaction_type: 'BUY', status: 'OPEN', quantity: 75, filled_quantity: 0, pending_quantity: 75,
    price: 100.5, average_price: 0, trigger_price: 0, order_type: 'LIMIT', product: 'NRML',
    variety: 'regular', account, order_timestamp: nowIst(),
  }));
  await page.route('**/api/charts/paper-status', (route) => route.fulfill({
    status: 200, contentType: 'application/json',
    body: JSON.stringify({ branch: 'main', enabled: false, active: false }),
  }));
  await page.route(/\/api\/orders\/?(\?.*)?$/, (route) => {
    if (route.request().method() !== 'GET') return route.continue();
    return route.fulfill({
      status: 200, contentType: 'application/json',
      body: JSON.stringify({ rows, refreshed_at: new Date().toISOString() }),
    });
  });
  await page.route('**/api/orders/algo/recent**', (route) => route.fulfill({
    status: 200, contentType: 'application/json', body: '[]',
  }));
}

test.describe('activity card — b50c2524 UX changes', () => {
  test.use({ viewport: { width: 1440, height: 900 } });
  test.setTimeout(60_000);

  // ── assertion 1 + 2 ────────────────────────────────────────────────────
  // The /orders Activity card is the OrderBook card; its header carries the
  // account dropdown (ActivityAccountSelect, `.act-acct`) only when the loaded
  // rows span more than one account. A mocked two-account feed makes that
  // deterministic. (Selectors: the header is the shared CardHeader
  // `.card-header`; the dropdown's shared class is `.act-acct`.)
  test('header account dropdown present when multi-account; inline tabrow dropdown absent', async ({ page }) => {
    await loginAsAdmin(page);
    await mockTwoAccountOrders(page);
    await page.goto('/orders', { waitUntil: 'domcontentloaded' });

    const activityCard = page.locator('section.bucket-card-activity');
    await expect(activityCard, 'activity card renders').toBeVisible({ timeout: 20_000 });
    await activityCard.scrollIntoViewIfNeeded();
    await expect(activityCard.locator('.order-card').first(), 'orders loaded').toBeVisible({ timeout: 20_000 });

    const headerDropdown = activityCard.locator('.card-header .act-acct');
    await expect(headerDropdown, 'header .act-acct is visible').toBeVisible({ timeout: 15_000 });

    const trigger = headerDropdown.locator('.rbq-multi-trigger');
    await expect(trigger, 'placeholder is "All accounts"').toContainText('All accounts');

    // Computed min-width >= 11rem (176px).
    const minWidth = await headerDropdown.evaluate(el => parseFloat(getComputedStyle(el).minWidth));
    expect(minWidth, 'act-acct min-width >= 176px (11rem)').toBeGreaterThanOrEqual(176);

    // Both accounts' rows show with no filter; picking T1 narrows to T1.
    await expect(activityCard.getByText('RBQ-ACT1').first()).toBeVisible({ timeout: 10_000 });
    await expect(activityCard.getByText('RBQ-ACT2').first()).toBeVisible();
    await trigger.click();
    await page.locator('[role="option"]', { hasText: 'T1' }).first().click();
    await page.keyboard.press('Escape');
    await expect(activityCard.getByText('RBQ-ACT2'), 'T2 row filtered out').toHaveCount(0);
    await expect(activityCard.getByText('RBQ-ACT1').first()).toBeVisible();

    // Assertion 2: inline tab-row dropdown MUST be absent regardless.
    await expect(activityCard.locator('.lp-tabrow-acct'), '.lp-tabrow-acct must not exist').toHaveCount(0);
  });

  test('header account dropdown fits a 375px phone viewport', async ({ page }) => {
    await page.setViewportSize({ width: 375, height: 800 });
    await loginAsAdmin(page);
    await mockTwoAccountOrders(page);
    await page.goto('/orders', { waitUntil: 'domcontentloaded' });

    const dropdown = page.locator('section.bucket-card-activity .card-header .act-acct');
    await expect(dropdown).toBeVisible({ timeout: 20_000 });
    await dropdown.scrollIntoViewIfNeeded();
    const box = await dropdown.boundingBox();
    expect(box, 'dropdown has a box').not.toBeNull();
    expect(box.x, 'starts inside the viewport').toBeGreaterThanOrEqual(0);
    expect(box.x + box.width, 'ends inside the 375px viewport').toBeLessThanOrEqual(375);
    const docW = await page.evaluate(() => document.documentElement.scrollWidth);
    expect(docW, 'no horizontal page overflow').toBeLessThanOrEqual(376);
  });

  test('Agents / System / Conn tabs use 2-column layout at desktop, 1-col at mobile', async ({ page }) => {
    await loginAsAdmin(page);
    await mockTwoAccountOrders(page);
    await page.goto('/activity', { waitUntil: 'domcontentloaded' });

    const panel = page.locator('.activity-page-body');
    await expect(panel, 'activity page body visible').toBeVisible({ timeout: 20_000 });

    const logRows = panel.locator('.log-panel.log-rows');

    for (const [name, re] of [['Agents', /agents/i], ['System', /system/i], ['Conn', /conn/i]]) {
      const tab = panel.locator('[role="tab"]').filter({ hasText: re }).first();
      await expect(tab, `${name} tab rendered`).toBeVisible({ timeout: 10_000 });
      await tab.click();
      await expect(tab).toHaveAttribute('aria-selected', 'true', { timeout: 5_000 });
      await expect(logRows, `.log-panel.log-rows visible after ${name} tab click`).toBeVisible({ timeout: 5_000 });
      const lay = await logRows.evaluate(layoutOf);
      expect(lay, `${name} tab: 2-column grid at 1440px`).toEqual({ display: 'grid', tracks: 2 });
    }

    // Mobile viewport collapse (Conn tab still selected).
    await page.setViewportSize({ width: 800, height: 600 });
    await expect.poll(() => logRows.evaluate((el) => getComputedStyle(el).display),
      { message: 'Conn tab: layout collapses to a single block column at 800px' }).toBe('block');
  });

  test('ActivityLogModal Conn tab uses the 2-column layout', async ({ page }) => {
    await loginAsAdmin(page);
    await mockTwoAccountOrders(page);
    await page.goto('/orders', { waitUntil: 'domcontentloaded' });
    await expect(page.locator('.bucket-card-entry')).toBeVisible({ timeout: 30_000 });

    // `h` opens the modal (skipped while an input has focus, so click a neutral spot first).
    await page.locator('body').click({ position: { x: 400, y: 100 } });
    await page.keyboard.press('h');
    const overlay = page.locator('[role="dialog"][aria-label="Activity log"]');
    await expect(overlay, 'ActivityLogModal overlay appears').toBeVisible({ timeout: 10_000 });

    const connTab = overlay.locator('[role="tab"]').filter({ hasText: /conn/i }).first();
    await connTab.click();
    await expect(connTab, 'Conn tab selected').toHaveAttribute('aria-selected', 'true', { timeout: 5_000 });

    const modalLogRows = overlay.locator('.log-panel.log-rows');
    await expect(modalLogRows, 'modal .log-panel.log-rows present').toBeVisible({ timeout: 5_000 });
    const lay = await modalLogRows.evaluate(layoutOf);
    expect(lay, 'ActivityLogModal Conn tab: 2-column grid at 1440px').toEqual({ display: 'grid', tracks: 2 });
  });
});
