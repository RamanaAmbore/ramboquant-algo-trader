/**
 * navstrip_breakdown_label_sync.spec.js
 *
 * Cross-surface label sync regression (2026-12). NavStrip's P pill slot 1
 * ("Market P&L") and slot 2 ("Model P&L") each expose a click-to-pin label
 * popup (`data-testid` ps-p1-label-trigger / ps-p2-label-trigger, an
 * InfoHint with `hideButton` + `anchor`). The value-click breakdown popup
 * (NavBreakdown.svelte) shows the same two metrics as grid headers, a
 * caption, and CSV headers. This spec pins that all of those surfaces use
 * the same wording, and that the label popup is a separate control from
 * the value-click breakdown.
 *
 * Verifies:
 *   1. P1 / P2 label popups open with their own title ("Market P&L" /
 *      "Model P&L") and a one-slot explanation.
 *   2. Clicking a P1 / P2 label trigger opens ONLY the label popup, never
 *      the NavBreakdown panel (`.ps-breakdown-panel` stays absent).
 *   3. The label-popup titles, NavBreakdown grid headers and NavBreakdown
 *      caption agree on wording, and the Market -> Model order matches
 *      the grid's left-to-right column order.
 *
 * CSV headers are pinned by navbreakdown_daypnl_ssot.spec.js (static
 * source check), not re-downloaded here.
 *
 * Run:
 *   cd frontend && npx playwright test navstrip_breakdown_label_sync
 */

import { test, expect } from '@playwright/test';
import { loginAsAdmin } from './fixtures/auth.js';

const MARKET = 'Market P&L';
const MODEL = 'Model P&L';

/** @param {import('@playwright/test').Page} page */
async function openPulse(page) {
  await loginAsAdmin(page);
  await page.goto('/pulse', { waitUntil: 'domcontentloaded' }).catch(() => {});
  // Hard expectation, not a soft skip: the admin test account always
  // carries position data, so a missing strip is a real failure.
  await expect(page.locator('.ps-strip')).toBeVisible({ timeout: 20000 });
}

/** The single pinned InfoHint panel currently rendered (singleton). */
function labelPanel(page) {
  return page.locator('.info-popout.ih-panel');
}

test.describe('NavStrip P pill label popups stay in sync with NavBreakdown', () => {
  test('P1 label popup is titled "Market P&L" and explains realised + unrealised vs prior settlement', async ({ page }) => {
    test.setTimeout(60000);
    await openPulse(page);

    await page.getByTestId('ps-p1-label-trigger').click();
    const panel = labelPanel(page);
    await expect(panel).toBeVisible();
    await expect(panel.locator('.ih-panel-title')).toHaveText(MARKET);
    await expect(panel).toContainText('prior settlement snapshot');
    await expect(panel).toContainText('all accounts');
  });

  test('P2 label popup is titled "Model P&L" and carries the frozen-vol / F&O-only definition', async ({ page }) => {
    test.setTimeout(60000);
    await openPulse(page);

    await page.getByTestId('ps-p2-label-trigger').click();
    const panel = labelPanel(page);
    await expect(panel).toBeVisible();
    await expect(panel.locator('.ih-panel-title')).toHaveText(MODEL);
    await expect(panel).toContainText('F&O');
    await expect(panel).toContainText('frozen-vol');
    await expect(panel).toContainText("since this morning's baseline");
  });

  test('clicking a P1 or P2 label trigger opens only its label popup, never the NavBreakdown panel', async ({ page }) => {
    test.setTimeout(60000);
    await openPulse(page);

    for (const testId of ['ps-p1-label-trigger', 'ps-p2-label-trigger']) {
      await page.getByTestId(testId).click();
      await expect(labelPanel(page)).toBeVisible();
      // The value-click breakdown must stay closed: the label is a
      // sibling element with its own handler, not a value span.
      await expect(page.locator('.ps-breakdown-panel')).toHaveCount(0);
      // Dismiss by re-clicking the same trigger before the next loop turn.
      await page.getByTestId(testId).click();
      await expect(labelPanel(page)).toBeHidden();
    }
  });

  test('label-popup titles, NavBreakdown grid headers and caption agree, in Market -> Model order', async ({ page }) => {
    test.setTimeout(90000);
    await openPulse(page);

    // 1. Read the two label-popup titles. textContent, not innerText: the
    //    panel title is CSS text-transform:uppercase, which innerText applies.
    await page.getByTestId('ps-p1-label-trigger').click();
    const p1Title = (await labelPanel(page).locator('.ih-panel-title').textContent() ?? '').trim();
    await page.getByTestId('ps-p1-label-trigger').click();
    await expect(labelPanel(page)).toBeHidden();

    await page.getByTestId('ps-p2-label-trigger').click();
    const p2Title = (await labelPanel(page).locator('.ih-panel-title').textContent() ?? '').trim();
    await page.getByTestId('ps-p2-label-trigger').click();
    await expect(labelPanel(page)).toBeHidden();

    expect(p1Title).toBe(MARKET);
    expect(p2Title).toBe(MODEL);

    // 2. Open the value-click breakdown for the P pill (slot 1 value).
    const pValue = page.locator('.ps-strip .ps-agg').first().locator('.ps-agg-v').first();
    await pValue.click();
    const panel = page.locator('.ps-breakdown-panel');
    await expect(panel).toBeVisible();

    // 3. Grid headers, left to right.
    const grid = panel.locator('.nav-bd-ag');
    await expect(grid.locator('.ag-header-cell-text').filter({ hasText: MARKET })).toBeVisible({ timeout: 15000 });
    const headers = (await grid.locator('.ag-header-cell-text').allTextContents()).map((h) => h.trim());
    const idxMarket = headers.indexOf(p1Title);
    const idxModel = headers.indexOf(p2Title);
    expect(idxMarket, `grid must have a "${p1Title}" header`).toBeGreaterThan(-1);
    expect(idxModel, `grid must have a "${p2Title}" header`).toBeGreaterThan(-1);
    expect(idxMarket, 'Market P&L must sit left of Model P&L').toBeLessThan(idxModel);

    // 4. Caption names the same two metrics, in the same order as the grid.
    const caption = (await panel.locator('.nav-bd-caption span').textContent() ?? '').trim();
    const capMarket = caption.indexOf(p1Title);
    const capModel = caption.indexOf(p2Title);
    expect(capMarket, `caption must name "${p1Title}"`).toBeGreaterThan(-1);
    expect(capModel, `caption must name "${p2Title}"`).toBeGreaterThan(-1);
    expect(capMarket, 'caption must list Market P&L before Model P&L').toBeLessThan(capModel);
    // Caption must not carry the retired "Day" wording for either metric.
    expect(caption).not.toContain('Day Market P&L');
    expect(caption).not.toContain('Day Model P&L');

    // 5. Caption's Model clause matches the label popup's definition
    //    substance (same frozen-vol, since-this-morning reprice basis).
    expect(caption).toContain('frozen-vol');
    expect(caption).toContain("since this morning's baseline");
  });
});
