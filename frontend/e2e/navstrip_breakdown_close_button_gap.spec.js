/**
 * navstrip_breakdown_close_button_gap.spec.js
 *
 * Regression test for the 2026-10-17 fix: NavStrip's NavBreakdown popup had
 * a visible gap between the close button and the panel's right edge when
 * content scrolled, due to the scrollbar's gutter eating into the shared
 * scrolling container (which also held the header). The fix moves the scroll
 * to an inner `.ps-bd-body` wrapper, keeping the header outside any scrolling.
 *
 * Root cause: `.ps-breakdown-panel` had `overflow-y: auto` directly on the
 * popup container (the same element holding `.ps-bd-header`). When content
 * tall enough to scroll appeared, the scrollbar gutter reduced the available
 * width for ALL children including the header — visibly pushing `.ps-bd-close`
 * left of the panel's true right edge. Other dark-theme popups
 * (BrokerHealthBadge, ChartModal, etc.) use the `.algo-modal` convention:
 * header OUTSIDE the scroll box, only the body scrolls → close button never
 * shifts.
 *
 * The fix:
 * - `.ps-breakdown-panel`: `overflow: hidden; display: flex; flex-direction: column;`
 * - `.ps-bd-body`: new wrapper with `overflow-y: auto; flex: 1 1 auto; min-height: 0;`
 * - Header `.ps-bd-header` stays outside scroll → right padding always controls
 *   the close button's distance from the panel's true right edge.
 *
 * Verifies:
 *   1. Breakdown popup opens on pill click (P/M/H values — 2026-12: C folded into M).
 *   2. Close button's right edge is aligned with panel right edge minus
 *      the canonical header padding (0.85rem = ~13.6px at 16px root font).
 *   3. BrokerHealthBadge's close button has the same distance (consistency).
 *   4. On mobile viewport with tall content (if achievable), header doesn't
 *      shift even when body scrolls.
 *
 * Run:
 *   cd frontend && npx playwright test navstrip_breakdown_close_button_gap
 */

import { test, expect } from '@playwright/test';
import { loginAsAdmin } from './fixtures/auth.js';
import { mockMarketStatus } from './fixtures/marketStatus.js';
import { blockLiveTicks } from './fixtures/derivMock.js';
import { mockEmptyBooks } from './fixtures/watchlistMock.js';

/** Admin identity for /api/auth/whoami (the caps the admin role holds in rbac.js). */
const ADMIN_WHOAMI = {
  username: 'rambo', role: 'admin', display_name: 'Test Operator',
  caps: ['view_aggregate', 'view_all_books', 'view_settings_readonly', 'view_audit',
    'view_brokers', 'view_pulse', 'view_charts', 'view_market_summary', 'view_strategies',
    'manage_brokers', 'test_broker_connection', 'run_simulator', 'export_reports',
    'view_nav', 'trigger_nav_compute'],
};

/**
 * Mock the /pulse shell: whoami as admin, market open, live ticks blocked, the
 * books empty, and any other /api answered with an empty object. Nothing
 * reaches the dev backend.
 */
async function mockPulseShell(page) {
  await page.route('**/api/**', (r) =>
    r.fulfill({ status: 200, contentType: 'application/json', body: '{}' }));
  await page.route('**/api/auth/whoami', (r) =>
    r.fulfill({ status: 200, contentType: 'application/json', body: JSON.stringify(ADMIN_WHOAMI) }));
  await mockMarketStatus(page, { nse_open: true, mcx_open: true });
  await blockLiveTicks(page);
  await mockEmptyBooks(page);
  // One healthy account so the navbar broker-chip (and its popup) always renders.
  await page.route('**/api/admin/broker-health', (r) => r.fulfill({
    status: 200, contentType: 'application/json',
    body: JSON.stringify({
      accounts: [{ account: 'ZG0790', broker: 'kite', state: 'green', reason: '', last_good_at: null, last_check_at: null }],
      ticker_idle: false, ticker_idle_reason: '',
    }),
  }));
  await page.route('**/api/admin/brokers', (r) => r.fulfill({
    status: 200, contentType: 'application/json', body: JSON.stringify([{ account: 'ZG0790', loaded: true }]),
  }));
}

const TIMEOUT = 30000;
// canonical-modal-header padding: 0.35rem 0.85rem
// Right padding is 0.85rem; at 16px root = ~13.6px
// We tolerate ±3px for rounding on different viewport sizes
const EXPECTED_RIGHT_PADDING_PX = 13.6;
const TOLERANCE_PX = 3;

/**
 * 2026-10-31 follow-up — operator reported "X button location inconsistent
 * on popup windows on navstrip, some flush to right-top corner, some with
 * a gap." Investigation (Playwright measurement across every popup
 * PositionStrip.svelte itself launches — all four P/M/C/H slots, desktop/
 * tablet/mobile) found the breakdown popup's close button is ALREADY
 * self-consistent across every slot and viewport (~14.6px right / 6.6px
 * top gap, matching BrokerHealthBadge's `.bh-close`, both built on the
 * shared `canonical-modal-header` convention) — no source change was
 * needed in PositionStrip.svelte/NavBreakdown.svelte.
 *
 * A read-only probe of the page-header-launched modals (ChartModal,
 * ActivityLogModal, the chase drawer — none of which PositionStrip.svelte
 * triggers, and ChartModal is explicitly out of scope for NavStrip work)
 * found the likely real source of the operator's report: ChartModal's
 * `.cm-close` sits flush at (0,0) relative to its panel — zero gap — while
 * ActivityLogModal's `.lp-close-btn` and the chase drawer's `.chd-close`
 * each carry a small but different gap. That inconsistency is a separate,
 * out-of-scope fix (see CLAUDE.md's "Things to Avoid"/UI card button group
 * conventions) and is intentionally NOT touched by this spec.
 *
 * This block adds a same-component cross-slot check (M/C/H, not just P)
 * so a future regression in any one slot is caught even though today all
 * four already match.
 */
test.describe('NavStrip breakdown close-button gap — all four slots (2026-10-31)', () => {
  test.beforeEach(async ({ page }) => {
    await loginAsAdmin(page);
    await mockPulseShell(page);
    await page.goto('/pulse', { waitUntil: 'domcontentloaded', timeout: TIMEOUT });
    await expect(page.locator('.ps-strip')).toBeVisible({ timeout: 15000 });
  });

  async function measureSlot(page, slotClass) {
    const value = page.locator(`.ps-strip ${slotClass}`)
      .locator('xpath=following-sibling::span[1][contains(@class, "ps-agg-v")]').first();
    await expect(value).toBeVisible({ timeout: 15000 });
    await value.click();
    const panel = page.locator('.ps-breakdown-panel');
    await expect(panel).toBeVisible({ timeout: 5000 });
    const panelBox = await panel.boundingBox();
    const closeBox = await panel.locator('.ps-bd-close').boundingBox();
    await page.keyboard.press('Escape');
    await expect(panel).not.toBeVisible({ timeout: 3000 });
    expect(panelBox, `${slotClass} breakdown panel box`).toBeTruthy();
    expect(closeBox, `${slotClass} breakdown close box`).toBeTruthy();
    return {
      rightGap: (panelBox.x + panelBox.width) - (closeBox.x + closeBox.width),
      topGap: closeBox.y - panelBox.y,
    };
  }

  test('P/M/H slots all share the same close-button gap', async ({ page }) => {
    test.setTimeout(60000);
    const strip = page.locator('.ps-strip');
    await expect(strip).toBeVisible({ timeout: 15000 });

    const results = {};
    // 2026-12: C pill removed (folded into M's 3rd value) — only P/M/H remain.
    for (const [slot, cls] of [['P', '.ps-k-p'], ['M', '.ps-k-m'], ['H', '.ps-k-h']]) {
      results[slot] = await measureSlot(page, cls);
    }

    const measured = Object.entries(results);
    expect(measured.length).toBe(3);

    const [, first] = measured[0];
    for (const [slot, gaps] of measured) {
      expect(Math.abs(gaps.rightGap - first.rightGap), `${slot} rightGap vs baseline`).toBeLessThanOrEqual(1);
      expect(Math.abs(gaps.topGap - first.topGap), `${slot} topGap vs baseline`).toBeLessThanOrEqual(1);
      // Same canonical-modal-header padding envelope as the rest of this file.
      expect(gaps.rightGap).toBeGreaterThanOrEqual(EXPECTED_RIGHT_PADDING_PX - TOLERANCE_PX);
      expect(gaps.rightGap).toBeLessThanOrEqual(EXPECTED_RIGHT_PADDING_PX + TOLERANCE_PX);
    }
  });
});

test.describe('NavStrip breakdown close-button gap regression', () => {
  test.beforeEach(async ({ page }) => {
    await loginAsAdmin(page);
    await mockPulseShell(page);
    await page.goto('/pulse', { waitUntil: 'domcontentloaded', timeout: TIMEOUT });
    await expect(page.locator('.ps-strip')).toBeVisible({ timeout: 15000 });
  });

  test('desktop: breakdown panel opens on P pill click', async ({ page }) => {
    test.setTimeout(60000);
    const strip = page.locator('.ps-strip');
    await expect(strip).toBeVisible({ timeout: 15000 });

    // Click the first P value (not the label, which opens InfoHint)
    const pValue = page.locator('.ps-strip .ps-k-p')
      .locator('xpath=following-sibling::span[1][contains(@class, "ps-agg-v")]')
      .first();
    await expect(pValue).toBeVisible({ timeout: 15000 });

    await pValue.click();
    const panel = page.locator('.ps-breakdown-panel');
    await expect(panel).toBeVisible({ timeout: 5000 });
  });

  test('desktop: close button distance from panel right edge matches canonical padding', async ({ page }) => {
    test.setTimeout(60000);
    const strip = page.locator('.ps-strip');
    await expect(strip).toBeVisible({ timeout: 15000 });

    // Open P breakdown
    const pValue = page.locator('.ps-strip .ps-k-p')
      .locator('xpath=following-sibling::span[1][contains(@class, "ps-agg-v")]')
      .first();
    await expect(pValue).toBeVisible({ timeout: 15000 });

    await pValue.click();
    const panel = page.locator('.ps-breakdown-panel');
    await expect(panel).toBeVisible({ timeout: 5000 });

    // Measure the panel and close button bounding boxes
    const panelBox = await panel.boundingBox();
    const closeBtn = panel.locator('.ps-bd-close');
    const closeBtnBox = await closeBtn.boundingBox();

    expect(panelBox).toBeTruthy();
    expect(closeBtnBox).toBeTruthy();

    // Calculate the distance from close button's right edge to panel's right edge
    const panelRightEdge = panelBox.x + panelBox.width;
    const closeBtnRightEdge = closeBtnBox.x + closeBtnBox.width;
    const distanceFromRight = panelRightEdge - closeBtnRightEdge;

    // The close button should be right-padded at ~13.6px (0.85rem canonical-modal-header padding)
    expect(distanceFromRight).toBeGreaterThanOrEqual(EXPECTED_RIGHT_PADDING_PX - TOLERANCE_PX);
    expect(distanceFromRight).toBeLessThanOrEqual(EXPECTED_RIGHT_PADDING_PX + TOLERANCE_PX);
  });

  test('desktop: close button position matches BrokerHealthBadge consistency check', async ({ page }, testInfo) => {
    // The navbar broker-chip that opens BrokerHealthBadge is hidden at phone
    // widths (it lives in the hamburger drawer), so this comparison is desktop-only.
    test.skip(testInfo.project.name === 'mobile-portrait', 'broker-chip is desktop-only navbar chrome');
    test.setTimeout(60000);
    const strip = page.locator('.ps-strip');
    await expect(strip).toBeVisible({ timeout: 15000 });

    // Open P breakdown
    const pValue = page.locator('.ps-strip .ps-k-p')
      .locator('xpath=following-sibling::span[1][contains(@class, "ps-agg-v")]')
      .first();
    await expect(pValue).toBeVisible({ timeout: 15000 });

    await pValue.click();
    const psPanel = page.locator('.ps-breakdown-panel');
    await expect(psPanel).toBeVisible({ timeout: 5000 });

    // Measure the NavStrip breakdown close button
    const psCloseBtn = psPanel.locator('.ps-bd-close');
    const psPanelBox = await psPanel.boundingBox();
    const psCloseBtnBox = await psCloseBtn.boundingBox();

    // Now open BrokerHealthBadge modal for comparison
    const chip = page.locator('.broker-chip').first();
    await expect(chip).toBeVisible({ timeout: 15000 });
    await chip.click();
    const bhModal = page.locator('.bh-modal');
    await expect(bhModal).toBeVisible({ timeout: 5000 });

    // Measure the BrokerHealthBadge close button
    const bhCloseBtn = bhModal.locator('.bh-close');
    const bhModalBox = await bhModal.boundingBox();
    const bhCloseBtnBox = await bhCloseBtn.boundingBox();

    // Both should have roughly the same right-edge distance from their panel right edges
    const psDistFromRight = (psPanelBox.x + psPanelBox.width) - (psCloseBtnBox.x + psCloseBtnBox.width);
    const bhDistFromRight = (bhModalBox.x + bhModalBox.width) - (bhCloseBtnBox.x + bhCloseBtnBox.width);

    // Both should be in the canonical padding range (13.6px ± 3px)
    expect(psDistFromRight).toBeGreaterThanOrEqual(EXPECTED_RIGHT_PADDING_PX - TOLERANCE_PX);
    expect(psDistFromRight).toBeLessThanOrEqual(EXPECTED_RIGHT_PADDING_PX + TOLERANCE_PX);
    expect(bhDistFromRight).toBeGreaterThanOrEqual(EXPECTED_RIGHT_PADDING_PX - TOLERANCE_PX);
    expect(bhDistFromRight).toBeLessThanOrEqual(EXPECTED_RIGHT_PADDING_PX + TOLERANCE_PX);

    // The two distances should also be very close to each other (within 1px, accounting for sub-pixel rendering)
    expect(Math.abs(psDistFromRight - bhDistFromRight)).toBeLessThanOrEqual(2);
  });

  test('desktop: header stays in place when body content scrolls', async ({ page }) => {
    // This test verifies the structural fix: that the header never moves
    // when the body scrolls. We measure the header's position before and
    // after scrolling the body internally.
    test.setTimeout(60000);
    const strip = page.locator('.ps-strip');
    await expect(strip).toBeVisible({ timeout: 15000 });

    // Open P breakdown (has multiple account rows if available)
    const pValue = page.locator('.ps-strip .ps-k-p')
      .locator('xpath=following-sibling::span[1][contains(@class, "ps-agg-v")]')
      .first();
    await expect(pValue).toBeVisible({ timeout: 15000 });

    await pValue.click();
    const panel = page.locator('.ps-breakdown-panel');
    await expect(panel).toBeVisible({ timeout: 5000 });

    // Measure the header's position
    const header = panel.locator('.ps-bd-header');
    const headerBoxBefore = await header.boundingBox();

    // Try to scroll the body (if there's scrollable content)
    const body = panel.locator('.ps-bd-body');

    // Force scrollable content so the structural check always runs: a spacer
    // taller than the body makes the body scroll while the header stays put.
    await body.evaluate((el) => {
      const spacer = document.createElement('div');
      spacer.style.height = '800px';
      el.appendChild(spacer);
    });
    expect(await body.evaluate((el) => el.scrollHeight)).toBeGreaterThan(await body.evaluate((el) => el.clientHeight));
    {
      await body.evaluate(el => el.scrollTop = el.scrollHeight);
      await expect.poll(() => body.evaluate((el) => el.scrollTop)).toBeGreaterThan(0);

      // Re-measure the header
      const headerBoxAfter = await header.boundingBox();

      // The header's position should NOT have changed
      expect(headerBoxAfter.x).toBe(headerBoxBefore.x);
      expect(headerBoxAfter.y).toBe(headerBoxBefore.y);
      expect(headerBoxAfter.width).toBe(headerBoxBefore.width);
      expect(headerBoxAfter.height).toBe(headerBoxBefore.height);

      // The close button should also be at the same position
      const closeBtn = header.locator('.ps-bd-close');
      const closeBtnBoxBefore = await closeBtn.boundingBox();
      await body.evaluate(el => el.scrollTop = 0);
      const closeBtnBoxAfter = await closeBtn.boundingBox();

      expect(closeBtnBoxAfter.x).toBe(closeBtnBoxBefore.x);
      expect(closeBtnBoxAfter.y).toBe(closeBtnBoxBefore.y);
    }
  });

  test('mobile-portrait: close button distance is consistent with canonical padding', async ({ page }) => {
    // Mobile viewport should also maintain the close button at the canonical distance
    test.setTimeout(60000);
    const strip = page.locator('.ps-strip');
    await expect(strip).toBeVisible({ timeout: 15000 });

    // Open P breakdown
    const pValue = page.locator('.ps-strip .ps-k-p')
      .locator('xpath=following-sibling::span[1][contains(@class, "ps-agg-v")]')
      .first();
    await expect(pValue).toBeVisible({ timeout: 15000 });

    await pValue.click();
    const panel = page.locator('.ps-breakdown-panel');
    await expect(panel).toBeVisible({ timeout: 5000 });

    // Measure the panel and close button
    const panelBox = await panel.boundingBox();
    const closeBtn = panel.locator('.ps-bd-close');
    const closeBtnBox = await closeBtn.boundingBox();

    expect(panelBox).toBeTruthy();
    expect(closeBtnBox).toBeTruthy();

    const panelRightEdge = panelBox.x + panelBox.width;
    const closeBtnRightEdge = closeBtnBox.x + closeBtnBox.width;
    const distanceFromRight = panelRightEdge - closeBtnRightEdge;

    // Same canonical padding check on mobile
    expect(distanceFromRight).toBeGreaterThanOrEqual(EXPECTED_RIGHT_PADDING_PX - TOLERANCE_PX);
    expect(distanceFromRight).toBeLessThanOrEqual(EXPECTED_RIGHT_PADDING_PX + TOLERANCE_PX);
  });

  test('mobile-portrait: ESC closes the breakdown', async ({ page }) => {
    // Bonus check: ESC works on mobile too
    test.setTimeout(60000);
    const strip = page.locator('.ps-strip');
    await expect(strip).toBeVisible({ timeout: 15000 });

    const pValue = page.locator('.ps-strip .ps-k-p')
      .locator('xpath=following-sibling::span[1][contains(@class, "ps-agg-v")]')
      .first();
    await expect(pValue).toBeVisible({ timeout: 15000 });

    await pValue.click();
    const panel = page.locator('.ps-breakdown-panel');
    await expect(panel).toBeVisible({ timeout: 5000 });

    // Press ESC
    await page.keyboard.press('Escape');
    await expect(panel).not.toBeVisible({ timeout: 3000 });
  });

  test('mobile-portrait: close button X click closes the breakdown', async ({ page }) => {
    test.setTimeout(60000);
    const strip = page.locator('.ps-strip');
    await expect(strip).toBeVisible({ timeout: 15000 });

    const pValue = page.locator('.ps-strip .ps-k-p')
      .locator('xpath=following-sibling::span[1][contains(@class, "ps-agg-v")]')
      .first();
    await expect(pValue).toBeVisible({ timeout: 15000 });

    await pValue.click();
    const panel = page.locator('.ps-breakdown-panel');
    await expect(panel).toBeVisible({ timeout: 5000 });

    // Click the close button
    const closeBtn = panel.locator('.ps-bd-close');
    await closeBtn.click();
    await expect(panel).not.toBeVisible({ timeout: 3000 });
  });
});
