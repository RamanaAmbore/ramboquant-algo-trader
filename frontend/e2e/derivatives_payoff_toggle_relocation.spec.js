/**
 * derivatives_payoff_toggle_relocation.spec.js — iteration 3 Payoff chart
 * cleanup: Holdings (`.legend-toggle`) and Draft (`.payoff-draft-toggle`)
 * toggles relocate out of, respectively, the bottom `.payoff-legend` row
 * and the CardHeader's `right()` snippet, into a new top-right overlay
 * (`.payoff-toggle-stack`) INSIDE the chart canvas (`.payoff-svg-stack`),
 * stacked two rows — Holdings first, Draft second.
 *
 * Covers:
 *   1. Holdings toggle (always rendered on the derivatives page — the
 *      caller passes a real boolean, never null) is inside
 *      `.payoff-toggle-stack`, and `.payoff-legend` no longer contains a
 *      `.legend-toggle` at all.
 *   2. Once a draft leg exists for the viewed underlying, the Draft
 *      toggle renders inside the SAME `.payoff-toggle-stack` as the
 *      second row, and the CardHeader's own right-zone (`.ch-right`)
 *      no longer contains it.
 *   3. Both toggles' existing gating/click behaviour (class/text flips
 *      on click) is unchanged by the relocation.
 *   4. In the WORST-case two-row (Holdings + Draft) scenario: the
 *      top-left `.payoff-stats` overlay and the zoomed-in
 *      `.payoff-reset` pill never overlap the stack, via real
 *      bounding-box comparison (runs on desktop AND mobile projects).
 *
 * All /api/orders/drafts traffic goes through fixtures/draftsMock.js —
 * same convention `derivatives_payoff_draft_toggle.spec.js` established.
 */

import { test, expect } from '@playwright/test';
import { loginAsAdmin } from './fixtures/auth.js';
import { mockDrafts, futSymbol, monthAbbr, yearSuffix, draftInstrumentItems } from './fixtures/draftsMock.js';
import { FUTURE_EXPIRY } from './fixtures/futureExpiry.js';
import { blockLiveTicks, mockDerivativesApi, optionRow, DEFAULT_SYM } from './fixtures/derivMock.js';

const DERIV = '/admin/derivatives?u=NIFTY';
// Near-month (+1), never hardcoded — see draftsMock.js's own comment on why
// a fixed month/year goes stale and silently drops the draft row once that
// contract expires off the real instrument master.
const NIFTY_LEG_LABEL = monthAbbr(1) + yearSuffix(1); // e.g. "JAN27"
const NIFTY_ROWS = [
  { id: 9001, symbol: futSymbol('NIFTY', 1), exchange: 'NFO', transaction_type: 'BUY',
    quantity: 75, initial_price: 25000, account: 'ZG0790' },
];

async function waitForShell(page) {
  await expect(page.locator('button#opt-und')).toBeVisible({ timeout: 20_000 });
}

test.describe('Payoff chart — Holdings/Draft relocated into the canvas top-right corner', () => {
  test('Holdings toggle renders inside .payoff-toggle-stack; .payoff-legend has no .legend-toggle', async ({ page }) => {
    test.setTimeout(120_000);
    await loginAsAdmin(page);
    await blockLiveTicks(page);
    await mockDerivativesApi(page, { rows: [optionRow()] });
    await mockDrafts(page, []);
    await page.goto(DERIV, { waitUntil: 'domcontentloaded', timeout: 30_000 });
    await waitForShell(page);

    const card = page.locator('.opt-payoff').first();
    await expect(card).toBeVisible({ timeout: 20_000 });

    const stack = card.locator('.payoff-toggle-stack');
    await expect(stack).toBeVisible({ timeout: 15_000 });

    const holdingsInStack = stack.locator('button.legend-toggle', { hasText: 'HOLDINGS' });
    await expect(holdingsInStack).toBeVisible({ timeout: 10_000 });

    // Bottom legend row no longer carries the Holdings toggle.
    const legend = card.locator('.payoff-legend').first();
    await expect(legend).toBeVisible({ timeout: 10_000 });
    await expect(legend.locator('button.legend-toggle')).toHaveCount(0);
    await expect(legend.locator('button:has-text("HOLDINGS")')).toHaveCount(0);

    // Clicking still flips state (relocation changed layout only).
    const pressedBefore = await holdingsInStack.getAttribute('aria-pressed');
    await holdingsInStack.click();
    await expect(holdingsInStack).not.toHaveAttribute('aria-pressed', pressedBefore ?? '');
    // Note: this is the ONE-row (Holdings only) case. The top-left
    // `.payoff-stats` / zoom-reset collision checks below deliberately
    // run in the WORST-case two-row (Holdings + Draft) scenario instead
    // — see the next two tests.
  });

  test('Draft toggle, once present, renders in .payoff-toggle-stack as the second row — not in the CardHeader', async ({ page }) => {
    test.setTimeout(120_000);
    await loginAsAdmin(page);
    await blockLiveTicks(page);
    await mockDerivativesApi(page, { rows: [optionRow()], items: [...draftInstrumentItems(NIFTY_ROWS), { s: DEFAULT_SYM, e: 'NFO', t: 'CE', ls: 25, ts: 0.05, u: 'NIFTY', x: FUTURE_EXPIRY, k: 25000 }] });
    await mockDrafts(page, NIFTY_ROWS);
    await page.goto(DERIV, { waitUntil: 'domcontentloaded', timeout: 30_000 });

    const leg = page.locator('.cand-row.cand-draft', { hasText: NIFTY_LEG_LABEL }).first();
    await expect(leg).toBeVisible({ timeout: 30_000 });

    const card = page.locator('.opt-payoff').first();
    const stack = card.locator('.payoff-toggle-stack');
    await expect(stack).toBeVisible({ timeout: 15_000 });

    const draftInStack = stack.locator('button.payoff-draft-toggle');
    await expect(draftInStack).toBeVisible({ timeout: 15_000 });
    await expect(draftInStack).toHaveText(/DRAFT (ON|OFF)/);

    // Draft is the SECOND row — Holdings (first) precedes it in the
    // stack's own DOM order.
    const stackButtons = stack.locator('button');
    await expect(stackButtons).toHaveCount(2);
    await expect(stackButtons.nth(0)).toHaveClass(/legend-toggle/);
    await expect(stackButtons.nth(1)).toHaveClass(/payoff-draft-toggle/);

    // CardHeader's own right-zone no longer renders it.
    const headerRight = card.locator('.ch-right').first();
    await expect(headerRight.locator('button.payoff-draft-toggle')).toHaveCount(0);

    // Click still flips ON/OFF (relocation changed layout only).
    const wasOn = await draftInStack.evaluate((el) => el.classList.contains('is-on'));
    await draftInStack.click();
    const isOnAfter = await draftInStack.evaluate((el) => el.classList.contains('is-on'));
    expect(isOnAfter).toBe(!wasOn);

    // This spec runs across desktop AND mobile Playwright projects (no
    // per-file viewport restriction) — on a narrow mobile viewport the
    // top-left `.payoff-stats` overlay's wide numeric values and the
    // new top-right toggle stack are the two most likely things to
    // collide. Checked HERE, in the two-row (Holdings + Draft) scenario
    // — the worst case the CSS `top`/`right` offsets were sized for —
    // not the one-row case, which would pass even if the stack's real
    // height estimate were wrong. Both are position:absolute inside the
    // same chart canvas — real screen rectangles, so this is viewport-
    // size-aware regardless of which CSS containing block each uses.
    const stats = card.locator('.payoff-stats').first();
    await expect(stats, 'the top-left stats overlay must render with the chart').toBeVisible({ timeout: 15_000 });
    const statsBox = await stats.boundingBox();
    const stackBox2 = await stack.boundingBox();
    expect(statsBox, 'stats overlay has a box').not.toBeNull();
    expect(stackBox2, 'toggle stack has a box').not.toBeNull();
    const noOverlap =
      statsBox.y >= stackBox2.y + stackBox2.height ||
      stackBox2.y >= statsBox.y + statsBox.height ||
      statsBox.x >= stackBox2.x + stackBox2.width ||
      stackBox2.x >= statsBox.x + statsBox.width;
    expect(noOverlap, `viewport=${page.viewportSize()?.width}px stats=${JSON.stringify(statsBox)} stack=${JSON.stringify(stackBox2)}`).toBe(true);
  });

  test('zoomed-in .payoff-reset pill never overlaps the two-row .payoff-toggle-stack (worst case)', async ({ page }) => {
    test.setTimeout(120_000);
    await loginAsAdmin(page);
    await blockLiveTicks(page);
    await mockDerivativesApi(page, { rows: [optionRow()], items: [...draftInstrumentItems(NIFTY_ROWS), { s: DEFAULT_SYM, e: 'NFO', t: 'CE', ls: 25, ts: 0.05, u: 'NIFTY', x: FUTURE_EXPIRY, k: 25000 }] });
    await mockDrafts(page, NIFTY_ROWS);
    await page.goto(DERIV, { waitUntil: 'domcontentloaded', timeout: 30_000 });

    const leg = page.locator('.cand-row.cand-draft', { hasText: NIFTY_LEG_LABEL }).first();
    await expect(leg).toBeVisible({ timeout: 30_000 });

    const card = page.locator('.opt-payoff').first();
    const stack = card.locator('.payoff-toggle-stack');
    await expect(stack).toBeVisible({ timeout: 15_000 });
    // Worst case: both rows (Holdings + Draft) actually present —
    // `.payoff-reset`'s own `top: 3.4rem` offset was sized for this.
    await expect(stack.locator('button')).toHaveCount(2);

    // Force the zoom-reset pill to appear — same hover+wheel, then
    // dispatchEvent-fallback pattern chart_overlays.spec.js already
    // uses for the sibling ChartWorkspace reset button.
    const svg = card.locator('.payoff-svg').first();
    const reset = card.locator('.payoff-reset');
    // Retry the zoom gesture (real wheel, then a dispatched wheel fallback) until the
    // reset pill appears. Each poll is a condition check, not a fixed sleep.
    await expect.poll(async () => {
      if (await reset.isVisible().catch(() => false)) return true;
      await svg.hover().catch(() => {});
      await page.mouse.wheel(0, -500).catch(() => {});
      await svg.evaluate((el) => {
        const r = el.getBoundingClientRect();
        el.dispatchEvent(new WheelEvent('wheel', {
          deltaY: -500, clientX: r.left + r.width / 2, clientY: r.top + r.height / 2,
          bubbles: true, cancelable: true,
        }));
      }).catch(() => {});
      return reset.isVisible().catch(() => false);
    }, { message: 'a zoom gesture must reveal the .payoff-reset pill', timeout: 20_000, intervals: [300] }).toBe(true);

    const resetBox = await reset.boundingBox();
    const stackBox = await stack.boundingBox();
    expect(resetBox).not.toBeNull();
    expect(stackBox).not.toBeNull();
    // No rectangle overlap — either box is entirely above/below OR
    // entirely left/right of the other.
    const noOverlap =
      resetBox.y >= stackBox.y + stackBox.height ||
      stackBox.y >= resetBox.y + resetBox.height ||
      resetBox.x >= stackBox.x + stackBox.width ||
      stackBox.x >= resetBox.x + resetBox.width;
    expect(noOverlap, `reset=${JSON.stringify(resetBox)} stack=${JSON.stringify(stackBox)}`).toBe(true);
  });
});
