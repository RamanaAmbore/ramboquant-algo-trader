/**
 * activity-panel.spec.ts
 *
 * Verifies the post-refactor behavior of the Activity panel unified row:
 *
 *   1. Per-tab filter visibility — account filter and level filter are shown
 *      only on tabs where they are meaningful (post-refactor correct behavior):
 *        - Orders tab:    account filter VISIBLE, level filter HIDDEN
 *        - Agents tab:    BOTH filters VISIBLE
 *        - System tab:    BOTH filters VISIBLE
 *        - Conn tab:      BOTH filters VISIBLE
 *        - Console tab:   NEITHER filter visible
 *        - Ticks tab:     NEITHER filter visible
 *        - News tab:      NEITHER filter visible
 *
 *   2. Unified row structure — single .log-tab-row contains:
 *        - .lp-label (card title)
 *        - .lp-sep (vertical separator)
 *        - .algo-tabs-strip (tab buttons)
 *        - .act-acct / .act-level-sel (account + level selectors)
 *        - .lp-card-btns (button group: search, expand/contract, collapse/expand,
 *          fullscreen/close, download)
 *
 *   3. Card button group — Search, Expand/Contract, Collapse/Expand, Fullscreen,
 *      Download buttons are present in .lp-card-btns inside .log-tab-row on:
 *        - /orders activity card
 *        - /activity page
 *        - ActivityLogModal (with Close instead of Fullscreen)
 *
 * Quality dimensions (per feedback_test_dimensions.md):
 *
 *   SSOT       — filters are driven by a single active-tab prop in
 *                ActivityLogSurface; unified row is single source of truth.
 *
 *   Performance — switching tabs and checking filter visibility
 *                completes within 5 s per assertion.
 *
 *   Stale code — both filters are hidden for Console/Ticks/News (they
 *                have no account or level semantics in the data layer).
 *
 *   Reusable   — .log-tab-row lives inside ActivityLogSurface so every
 *                surface (modal, card, page) inherits unified structure.
 *
 *   UX         — correct filter chrome on each tab prevents the operator
 *                from seeing controls that have no effect on visible rows.
 *
 * Current surfaces (updated 2026-12-23, all APIs mocked):
 *   - /activity page and ActivityLogModal host the tabbed LogPanel
 *     (unified header = `.lp-header-wrap`, CardHeader).
 *   - The /orders `section.bucket-card-activity` card is now the Order Book
 *     (OrderBook.svelte: status chips + card buttons, NO tabs); the tabbed
 *     activity surface there lives behind the Log hotkey / modal.
 *   - The log-level dropdown (`.act-level-sel`) was retired (LogPanel.svelte
 *     levelFilter JSDoc, 2026-10-02 audit): no tab renders it any more.
 *
 *   npx playwright test e2e/activity-panel.spec.ts --workers=1
 */

import { test, expect, type Page, type Locator } from '@playwright/test';
// @ts-ignore - plain JS fixture
import { loginAsAdmin } from './fixtures/auth.js';

// ── mocks ──────────────────────────────────────────────────────────────────

function nowIst() {
  return new Date(Date.now() + 5.5 * 3600_000).toISOString().slice(0, 19).replace('T', ' ');
}

/** Two accounts -> LogPanel's `_availableAccounts` has > 1 entry -> `.act-acct` renders. */
const ORDER_ROWS = () => ['ZG0790', 'ZG0791'].map((account, i) => ({
  order_id: `26010100001234${i}`,
  tradingsymbol: 'NIFTY26DEC25000CE',
  exchange: 'NFO',
  transaction_type: 'BUY',
  status: 'OPEN',
  quantity: 75,
  filled_quantity: 0,
  pending_quantity: 75,
  price: 100.5,
  average_price: 0,
  trigger_price: 0,
  order_type: 'LIMIT',
  product: 'NRML',
  variety: 'regular',
  account,
  order_timestamp: nowIst(),
}));

async function mockActivityApis(page: Page) {
  await page.route('**/api/charts/paper-status', (route) => route.fulfill({
    status: 200, contentType: 'application/json',
    body: JSON.stringify({ branch: 'main', enabled: false, active: false }),
  }));
  await page.route(/\/api\/orders\/?(\?.*)?$/, (route) => {
    if (route.request().method() !== 'GET') return route.continue();
    return route.fulfill({
      status: 200, contentType: 'application/json',
      body: JSON.stringify({ rows: ORDER_ROWS(), refreshed_at: new Date().toISOString() }),
    });
  });
  await page.route('**/api/orders/algo/recent**', (route) => route.fulfill({
    status: 200, contentType: 'application/json', body: '[]',
  }));
}

// ── helpers ────────────────────────────────────────────────────────────────

/**
 * Click a tab by its visible label text inside the given panel locator and
 * wait for it to become the selected tab (AlgoTabs sets aria-selected).
 */
async function clickTab(panel: Locator, label: RegExp | string, timeoutMs = 10_000) {
  const tab = panel.locator('.algo-tab', { hasText: label }).first();
  await expect(tab, `tab "${label}" is visible`).toBeVisible({ timeout: timeoutMs });
  await tab.click();
  await expect(tab, `tab "${label}" is selected`).toHaveAttribute('aria-selected', 'true', { timeout: 5_000 });
}

/** Account filter (.act-acct) visibility inside the given container. */
async function assertAccountFilter(container: Locator, visible: boolean, ctx: string) {
  const el = container.locator('.act-acct').first();
  if (visible) {
    await expect(el, `[${ctx}] account filter (.act-acct) VISIBLE`).toBeVisible({ timeout: 10_000 });
  } else {
    await expect(el, `[${ctx}] account filter (.act-acct) HIDDEN`).toHaveCount(0, { timeout: 5_000 });
  }
}

/**
 * Level filter (.act-level-sel): the control was retired, so it is hidden on
 * EVERY tab. `visible` is kept in the signature only to document the old
 * per-tab expectation at each call site.
 */
async function assertLevelFilter(container: Locator, _wasVisible: boolean, ctx: string) {
  const el = container.locator('.act-level-sel').first();
  await expect(el, `[${ctx}] level filter (.act-level-sel) retired -> HIDDEN`).toHaveCount(0, { timeout: 5_000 });
}

// ── /activity page — per-tab filter visibility ─────────────────────────────

// NOTE (product defect, the `account filter VISIBLE` tests below stay red on purpose):
// ActivityLogSurface defaults `hideInlineAccountFilter = true` ("header dropdown lives
// in the parent") but neither /activity nor ActivityLogModal mounts an
// ActivityAccountSelect, so those two surfaces have no account filter at all.
test.describe('per-tab filter visibility — /activity page', () => {
  test.describe.configure({ mode: 'default' });
  test.use({ viewport: { width: 1440, height: 900 } });
  test.setTimeout(90_000);

  let page: Page;

  test.beforeAll(async ({ browser }) => {
    const ctx = await browser.newContext({ baseURL: (test.info().project.use as any).baseURL });
    page = await ctx.newPage();
    await loginAsAdmin(page);
    await mockActivityApis(page);
    await page.goto('/activity', { waitUntil: 'domcontentloaded' });
  });

  test.afterAll(async () => {
    await page.close();
  });

  async function getActivityPage() {
    // The unified header (.lp-header-wrap) holds label + tabs + filters + card buttons.
    const header = page.locator('.lp-header-wrap').first();
    await expect(header, '.lp-header-wrap on /activity page').toBeVisible({ timeout: 15_000 });
    return { header, panel: header };
  }

  test('Orders tab: account filter VISIBLE, level filter HIDDEN', async () => {
    const { header, panel } = await getActivityPage();
    await clickTab(panel, /orders?/i);
    await assertAccountFilter(header, true, '/activity Orders tab');
    await assertLevelFilter(header, false, '/activity Orders tab');
  });

  test('Agents tab: account filter VISIBLE (level control retired)', async () => {
    const { header, panel } = await getActivityPage();
    await clickTab(panel, /agents?/i);
    await assertAccountFilter(header, true, '/activity Agents tab');
    await assertLevelFilter(header, true, '/activity Agents tab');
  });

  test('System tab: account filter VISIBLE (level control retired)', async () => {
    const { header, panel } = await getActivityPage();
    await clickTab(panel, /system/i);
    await assertAccountFilter(header, true, '/activity System tab');
    await assertLevelFilter(header, true, '/activity System tab');
  });

  test('Console tab: NEITHER filter visible', async () => {
    const { header, panel } = await getActivityPage();
    await clickTab(panel, /console/i);
    await assertAccountFilter(header, false, '/activity Console tab');
    await assertLevelFilter(header, false, '/activity Console tab');
  });

  test('News tab: NEITHER filter visible', async () => {
    const { header, panel } = await getActivityPage();
    await clickTab(panel, /news/i);
    await assertAccountFilter(header, false, '/activity News tab');
    await assertLevelFilter(header, false, '/activity News tab');
  });
});

// ── ActivityLogModal — per-tab filter visibility ───────────────────────────

test.describe('per-tab filter visibility — ActivityLogModal', () => {
  test.describe.configure({ mode: 'default' });
  test.use({ viewport: { width: 1440, height: 900 } });
  test.setTimeout(90_000);

  let page: Page;

  test.beforeAll(async ({ browser }) => {
    const ctx = await browser.newContext({ baseURL: (test.info().project.use as any).baseURL });
    page = await ctx.newPage();
    await loginAsAdmin(page);
    await mockActivityApis(page);
    await page.goto('/orders', { waitUntil: 'domcontentloaded' });
    await expect(page.locator('.bucket-card-entry')).toBeVisible({ timeout: 30_000 });
  });

  test.afterAll(async () => {
    await page.close();
  });

  async function openModal(): Promise<Locator> {
    // Open ActivityLogModal via the `h` keyboard shortcut (global hotkey wired
    // in +layout.svelte; skipped while an input/select/textarea is focused).
    const modal = page.locator('[role="dialog"][aria-label="Activity log"]');
    if (await modal.isVisible()) {
      await page.keyboard.press('Escape');
      await expect(modal).toHaveCount(0, { timeout: 5_000 });
    }
    await page.locator('body').click({ position: { x: 400, y: 100 } });
    await page.keyboard.press('h');
    await expect(modal, 'ActivityLogModal opens').toBeVisible({ timeout: 10_000 });
    return modal;
  }

  test('Conn tab: account filter VISIBLE (level control retired)', async () => {
    const modal = await openModal();
    await clickTab(modal, /conn/i);
    await assertAccountFilter(modal, true, 'Modal Conn tab');
    await assertLevelFilter(modal, true, 'Modal Conn tab');
  });

  test('Modal Orders tab: account filter VISIBLE, level filter HIDDEN', async () => {
    const modal = await openModal();
    await expect(modal.locator('.lp-header-wrap').first(), '.lp-header-wrap in modal').toBeVisible({ timeout: 8_000 });
    await clickTab(modal, /orders?/i);
    await assertAccountFilter(modal, true, 'Modal Orders tab');
    await assertLevelFilter(modal, false, 'Modal Orders tab');
  });

  test('Modal Console tab: NEITHER filter visible', async () => {
    const modal = await openModal();
    await expect(modal.locator('.lp-header-wrap').first(), '.lp-header-wrap in modal').toBeVisible({ timeout: 8_000 });
    await clickTab(modal, /console/i);
    await assertAccountFilter(modal, false, 'Modal Console tab');
    await assertLevelFilter(modal, false, 'Modal Console tab');
  });

  test('Modal has all five buttons with Close instead of Fullscreen', async () => {
    const modal = await openModal();
    await expect(modal.locator('.lp-header-wrap').first(), '.lp-header-wrap in modal').toBeVisible({ timeout: 8_000 });
    await assertButtonGroupModal(modal, 'ActivityLogModal');
  });
});

// ── Card button group ──────────────────────────────────────────────────────

// Card button group (CardHeader): Search (symbol filter) + Download CSV + Open
// fullscreen (card/page) or Close (modal). The old Expand/Contract and
// Collapse/Expand buttons were removed app-wide (5da7db7d7 "remove Collapse
// button app-wide"), so their absence is asserted instead of their presence.
async function assertCommonButtons(container: Locator, label: string) {
  const searchBtn = container.locator('button[aria-label*="symbol filter" i]').first();
  await expect(searchBtn, `[${label}] Search button present`).toBeVisible({ timeout: 10_000 });
  const dlBtn = container.locator('button[aria-label*="Download" i]').first();
  await expect(dlBtn, `[${label}] Download button present`).toBeVisible({ timeout: 5_000 });
  await expect(
    container.locator('button[aria-label="Expand panel"], button[aria-label="Contract panel"]'),
    `[${label}] Expand/Contract button retired`).toHaveCount(0);
  await expect(
    container.locator('button[aria-label="Collapse card"], button[aria-label="Expand card"]'),
    `[${label}] Collapse/Expand button retired`).toHaveCount(0);
}

async function assertButtonGroupCard(container: Locator, label: string) {
  await assertCommonButtons(container, label);
  const fsBtn = container.locator('button[aria-label="Open fullscreen"]').first();
  await expect(fsBtn, `[${label}] Fullscreen button present`).toBeVisible({ timeout: 5_000 });
}

async function assertButtonGroupModal(container: Locator, label: string) {
  await assertCommonButtons(container, label);
  const closeBtn = container.locator('button[aria-label="Close activity log"]').first();
  await expect(closeBtn, `[${label}] Close button present`).toBeVisible({ timeout: 5_000 });
  await expect(container.locator('button[aria-label="Open fullscreen"]'),
    `[${label}] Fullscreen replaced by Close in the modal`).toHaveCount(0);
}

test.describe('card button group — ActivityLogSurface', () => {
  test.use({ viewport: { width: 1440, height: 900 } });
  test.setTimeout(90_000);

  test('/orders card is the Order Book (no tabs); its card buttons are present', async ({ page }) => {
    await loginAsAdmin(page);
    await mockActivityApis(page);
    await page.goto('/orders', { waitUntil: 'domcontentloaded' });

    const card = page.locator('section.bucket-card-activity');
    await expect(card, 'order-book card renders').toBeVisible({ timeout: 25_000 });
    await card.scrollIntoViewIfNeeded();
    // The tabbed activity header is NOT part of this card any more.
    await expect(card.locator('.lp-header-wrap'), 'no tabbed LogPanel header on /orders card').toHaveCount(0);
    await expect(card.locator('.ob-sc').first(), 'status chips render').toBeVisible({ timeout: 15_000 });

    const dl = card.locator('button[aria-label*="Download" i]').first();
    await expect(dl, 'Order Book Download button present').toBeVisible({ timeout: 10_000 });
    const fs = card.locator('button[aria-label*="fullscreen" i]').first();
    await expect(fs, 'Order Book Fullscreen button present').toBeVisible({ timeout: 5_000 });
  });

  test('/activity page has all five card buttons (card context)', async ({ page }) => {
    await loginAsAdmin(page);
    await mockActivityApis(page);
    await page.goto('/activity', { waitUntil: 'domcontentloaded' });

    const body = page.locator('.activity-page-body');
    await expect(body, '.activity-page-body renders').toBeVisible({ timeout: 20_000 });
    await expect(page.locator('.lp-header-wrap').first(), '.lp-header-wrap on /activity').toBeVisible({ timeout: 15_000 });

    await assertButtonGroupCard(page.locator('body'), '/activity page');
  });

  // Search button smoke -- toggle the search input (moved from the /orders card,
  // which no longer hosts a LogPanel, to the /activity page).
  test('/activity page: Search button toggles a search input', async ({ page }) => {
    await loginAsAdmin(page);
    await mockActivityApis(page);
    await page.goto('/activity', { waitUntil: 'domcontentloaded' });

    const header = page.locator('.lp-header-wrap').first();
    await expect(header).toBeVisible({ timeout: 20_000 });

    const searchBtn = header.locator('button[aria-label*="symbol filter" i]').first();
    await expect(searchBtn, 'Search button present before click').toBeVisible({ timeout: 10_000 });

    await searchBtn.click();
    const searchInput = header.locator('input.grid-search-input').first();
    await expect(searchInput, 'search input visible after clicking Search').toBeVisible({ timeout: 5_000 });

    // Close with Escape: a second click on the button blurs the empty input first
    // (GridSearchButton._onBlur collapses it) and then re-toggles it open again.
    await searchInput.press('Escape');
    await expect(searchInput, 'search input hidden after Escape').not.toBeVisible({ timeout: 5_000 });
  });

  // Download button smoke -- clicking Download on the Orders tab exports CSV.
  test('/activity page: Download button triggers a file download', async ({ page }) => {
    await loginAsAdmin(page);
    await mockActivityApis(page);
    await page.goto('/activity', { waitUntil: 'domcontentloaded' });

    const header = page.locator('.lp-header-wrap').first();
    await expect(header, '.lp-header-wrap on /activity').toBeVisible({ timeout: 20_000 });
    await clickTab(header, /orders?/i);

    const dlBtn = page.locator('button[aria-label*="Download" i]').first();
    await expect(dlBtn, 'Download button visible').toBeVisible({ timeout: 10_000 });

    const [ download ] = await Promise.all([
      page.waitForEvent('download', { timeout: 10_000 }),
      dlBtn.click(),
    ]);

    const filename = download.suggestedFilename();
    expect(filename, `download filename contains "activity": "${filename}"`).toMatch(/activity/i);
    expect(filename, `download filename is a CSV: "${filename}"`).toMatch(/\.csv$/i);
  });
});

// ── Filter state across tab switches ───────────────────────────────────────

test.describe('filter state persists across tab switches', () => {
  test.use({ viewport: { width: 1440, height: 900 } });
  test.setTimeout(60_000);

  test('/activity page: filter chrome follows the active tab through a round trip', async ({ page }) => {
    await loginAsAdmin(page);
    await mockActivityApis(page);
    await page.goto('/activity', { waitUntil: 'domcontentloaded' });

    const header = page.locator('.lp-header-wrap').first();
    await expect(header, '.lp-header-wrap on /activity').toBeVisible({ timeout: 20_000 });

    // The log-level dropdown is retired: absent on every tab; the account filter
    // is hidden on Console. (Account-filter VISIBILITY on Orders/Agents/System/Conn
    // is asserted in the per-tab tests above.)
    await clickTab(header, /agents?/i);
    await expect(header.locator('.act-level-sel'), 'level filter absent on Agents tab').toHaveCount(0);

    await clickTab(header, /system/i);
    await expect(header.locator('.act-level-sel'), 'level filter absent on System tab').toHaveCount(0);

    await clickTab(header, /console/i);
    await assertAccountFilter(header, false, 'Console tab');

    // Back on Agents the level control is still absent.
    await clickTab(header, /agents?/i);
    await expect(header.locator('.act-level-sel'), 'level filter absent on Agents tab again').toHaveCount(0);
  });
});
