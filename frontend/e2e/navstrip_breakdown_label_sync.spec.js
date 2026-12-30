/**
 * navstrip_breakdown_label_sync.spec.js
 *
 * Cross-surface label sync regression (2026-12). P1 ("Day Market P&L") and
 * P2 ("Day Model P&L") originally each got their own per-slot click-to-pin
 * label popup (`data-testid` ps-p1/ps-p2-label-trigger). That trigger's own
 * visible "i" icon introduced a spacing inconsistency against slots 3/4,
 * which have no such icon (operator: "Make P1, P2 look like P3 and P4 in
 * nav strip") — the per-slot triggers are REMOVED. P1-P4 are now
 * structurally identical: a plain value span, then a pipe separator.
 *
 * Label info for all four slots now lives ONLY in the shared group "P"
 * InfoHint (the info-btn beside the "P" key label). This spec pins that
 * the group popup, and the value-click NavBreakdown breakdown popup, agree
 * on wording and on the Market -> Model -> P&L -> Expiry P&L order — the
 * popup wording uses the explicit "Day" prefix ("Day Market P&L" / "Day
 * Model P&L"), even though the compact NavStrip pill text itself dropped
 * it (operator decision, 2026-12-08).
 *
 * Verifies:
 *   1. P1-P4 render as four plain, structurally identical value spans with
 *      no per-slot label trigger — `ps-p1-label-trigger`/`ps-p2-label-trigger`
 *      and `.ps-label-trigger` are gone entirely.
 *   2. The shared group "P" InfoHint popup names all four metrics, with
 *      "Day Market P&L" and "Day Model P&L" (not the short pill text).
 *   3. The group popup wording, the NavBreakdown grid headers and the
 *      NavBreakdown caption agree, in the same Day Market -> Day Model
 *      order.
 *
 * CSV headers are pinned by navbreakdown_daypnl_ssot.spec.js (static
 * source check), not re-downloaded here.
 *
 * Run:
 *   cd frontend && npx playwright test navstrip_breakdown_label_sync
 */

import { test, expect } from '@playwright/test';
import { loginAsAdmin } from './fixtures/auth.js';
import { mockGroupCBookEnv } from './fixtures/groupC_strictEnv.js';

const DAY_MARKET = 'Day Market P&L';
const DAY_MODEL = 'Day Model P&L';

/** @param {import('@playwright/test').Page} page */
async function openPulse(page) {
  await loginAsAdmin(page);
  await mockGroupCBookEnv(page);
  await page.goto('/pulse', { waitUntil: 'domcontentloaded' }).catch(() => {});
  // Hard expectation, not a soft skip: the admin test account always
  // carries position data, so a missing strip is a real failure.
  await expect(page.locator('.ps-strip')).toBeVisible({ timeout: 20000 });
}

test.describe('NavStrip P pill — no per-slot label triggers; group popup and NavBreakdown agree', () => {
  test('P1-P4 have no per-slot label trigger — the icon that caused the spacing bug is gone', async ({ page }) => {
    test.setTimeout(60000);
    await openPulse(page);

    await expect(page.getByTestId('ps-p1-label-trigger')).toHaveCount(0);
    await expect(page.getByTestId('ps-p2-label-trigger')).toHaveCount(0);
    await expect(page.locator('.ps-label-trigger')).toHaveCount(0);

    // All four P-slot values render as plain, clickable spans.
    const pValues = page.locator('.ps-strip .ps-agg').first().locator('.ps-agg-v');
    await expect(pValues).toHaveCount(4);
  });

  test('group P InfoHint popup names all four metrics with the Day-prefixed wording', async ({ page }) => {
    test.setTimeout(60000);
    await openPulse(page);

    const chip = page.locator('.ps-strip .ps-k-p .info-btn').first();
    await expect(chip).toBeVisible({ timeout: 10000 });
    await chip.click();

    const popout = page.locator('.info-popout');
    await expect(popout).toBeVisible();
    const text = await popout.innerText();

    expect(text).toContain(`${DAY_MARKET}:`);
    expect(text).toContain(`${DAY_MODEL}:`);
    expect(text).toContain('Lifetime P&L:');
    expect(text).toContain('Expiry P&L:');
    // Market must precede Model, matching NavStrip's own left-to-right order.
    expect(text.indexOf(DAY_MARKET)).toBeLessThan(text.indexOf(DAY_MODEL));

    await chip.click(); // close, so it doesn't bleed into the next test
  });

  test('group popup wording, NavBreakdown grid headers and caption agree, in Day Market -> Day Model order', async ({ page }) => {
    test.setTimeout(90000);
    await openPulse(page);

    // 1. Group popup text (all four slots' definitions in one panel).
    const chip = page.locator('.ps-strip .ps-k-p .info-btn').first();
    await expect(chip).toBeVisible({ timeout: 10000 });
    await chip.click();
    const popout = page.locator('.info-popout');
    await expect(popout).toBeVisible();
    const popoutText = await popout.innerText();
    expect(popoutText).toContain(DAY_MARKET);
    expect(popoutText).toContain(DAY_MODEL);
    await chip.click();
    await expect(popout).toBeHidden();

    // 2. Open the value-click breakdown for the P pill (slot 1 value).
    const pValue = page.locator('.ps-strip .ps-agg').first().locator('.ps-agg-v').first();
    await pValue.click();
    const panel = page.locator('.ps-breakdown-panel');
    await expect(panel).toBeVisible();

    // 3. Grid headers, left to right.
    const grid = panel.locator('.nav-bd-ag');
    await expect(grid.locator('.ag-header-cell-text').filter({ hasText: DAY_MARKET })).toBeVisible({ timeout: 15000 });
    const headers = (await grid.locator('.ag-header-cell-text').allTextContents()).map((h) => h.trim());
    const idxMarket = headers.indexOf(DAY_MARKET);
    const idxModel = headers.indexOf(DAY_MODEL);
    expect(idxMarket, `grid must have a "${DAY_MARKET}" header`).toBeGreaterThan(-1);
    expect(idxModel, `grid must have a "${DAY_MODEL}" header`).toBeGreaterThan(-1);
    expect(idxMarket, 'Day Market P&L must sit left of Day Model P&L').toBeLessThan(idxModel);

    // 4. Caption names the same two metrics, in the same order as the grid.
    await panel.locator('.card-header .info-btn').click();
    const caption = ((await page.locator('.info-popout').textContent()) ?? '').trim();
    const capMarket = caption.indexOf(DAY_MARKET);
    const capModel = caption.indexOf(DAY_MODEL);
    expect(capMarket, `caption must name "${DAY_MARKET}"`).toBeGreaterThan(-1);
    expect(capModel, `caption must name "${DAY_MODEL}"`).toBeGreaterThan(-1);
    expect(capMarket, 'caption must list Day Market P&L before Day Model P&L').toBeLessThan(capModel);

    // 5. Caption's Model clause matches the group popup's definition
    //    substance (same frozen-vol, since-this-morning reprice basis).
    expect(caption).toContain('frozen-vol');
    expect(caption).toContain("since this morning's baseline");
  });
});
