/**
 * order_ticket_draft_footer_layout.spec.js
 *
 * Issue #24 (UI): the shared order footer (SymbolPanelFooter) puts the action
 * button on the SAME ROW as the margin chip / message, pinned to the right
 * edge, with or without a chip (draft mode shows none). Mobile keeps the
 * stacked container and the button stays fully inside the viewport.
 *
 * Mocked: the page never needs a live API (positions/quote calls fail fast
 * against the dead proxy target and only affect the chip text, which these
 * assertions do not depend on).
 */
import { test, expect } from '@playwright/test';
import { loginAsAdmin } from './fixtures/auth.js';
import { mockMarketStatus } from './fixtures/marketStatus.js';

const PREFILL = {
  symbol: 'NIFTY26DEC24000CE', exchange: 'NFO', side: 'BUY', qty: 50, lotSize: 50,
  account: 'TEST001', accounts: ['TEST001'], action: 'open',
};

async function openTicket(page) {
  await mockMarketStatus(page, { nse_open: true, mcx_open: true });
  await loginAsAdmin(page);
  await page.goto('/dashboard', { waitUntil: 'domcontentloaded' });
  await page.waitForFunction(
    () => typeof /** @type {any} */ (window).__stores?.openOrderTicketModal === 'function',
    null, { timeout: 15_000 });
  await page.evaluate((p) => /** @type {any} */ (window).__stores.openOrderTicketModal(p), PREFILL);
  await expect(page.locator('.oes-modal').first()).toBeVisible({ timeout: 8_000 });
  await expect(page.locator('.oes-common-submit').first()).toBeVisible({ timeout: 8_000 });
}

/** Box of a selector, or null. */
function box(page, sel) {
  return page.evaluate((s) => {
    const e = document.querySelector(s);
    if (!e) return null;
    const b = e.getBoundingClientRect();
    return { x: b.x, y: b.y, w: b.width, h: b.height, r: b.right, cy: b.y + b.height / 2 };
  }, sel);
}

const CHIP = '.oes-common-row > .oes-margin-pill, .oes-common-row > .oes-notice, .oes-common-row > .oes-cold-prompt, .oes-common-row > .oes-sticky-result';

test.describe('Footer layout — action button shares the margin-chip row, pinned right', () => {
  test('chip and button share one row; button hugs the right edge, with a chip and without (draft)', async ({ page }) => {
    await openTicket(page);
    // Desktop-only assertion; the stacked mobile footer is covered by the next test.
    if (page.viewportSize().width < 900) { await expect(page.locator('.oes-common-actions').first()).toBeVisible(); return; }

    // Non-draft: a chip (margin / notice / prompt) exists and shares the row.
    // Polled: the chip mounts with a short entry transition.
    await expect.poll(async () => {
      const c = await box(page, CHIP);
      const b = await box(page, '.oes-common-submit');
      return c && b ? Math.abs(c.cy - b.cy) : 999;
    }, { message: 'chip and button vertically share one row' }).toBeLessThan(4);
    const chip = await box(page, CHIP);
    const row = await box(page, '.oes-common-row');
    const btn = await box(page, '.oes-common-submit');
    expect(btn.x, 'button sits to the right of the chip').toBeGreaterThanOrEqual(chip.r - 1);
    expect(row.r - btn.r, 'button pinned to the right edge of the row').toBeLessThan(2);

    // Draft: no margin chip, yet the button still packs to the right edge.
    await page.locator('.oes-modal .ot-draft-toggle input[type="checkbox"]').first().click();
    await expect(page.locator('.oes-common-submit.draft-d-prefix').first()).toBeVisible();
    const row2 = await box(page, '.oes-common-row');
    const btn2 = await box(page, '.oes-common-submit');
    expect(row2.r - btn2.r, 'draft button still pinned right with no chip').toBeLessThan(2);
    expect(btn2.x, 'draft button is not stranded at the left edge').toBeGreaterThan(row2.x + row2.w / 2);
  });

  test('footer keeps the stacked container and the button stays inside the viewport', async ({ page }) => {
    await openTicket(page);
    const vw = page.viewportSize().width;
    // Mobile-only layout assertion (the desktop project only checks the
    // container is present; desktop geometry is covered by the previous test).
    if (vw >= 900) { await expect(page.locator('.oes-common-actions').first()).toBeVisible(); return; }

    await expect(page.locator('.oes-common-actions').first()).toHaveCSS('flex-direction', 'column');
    const btn = await box(page, '.oes-common-submit');
    const row = await box(page, '.oes-common-row');
    expect(btn.r, 'button right edge inside the viewport').toBeLessThanOrEqual(vw);
    expect(btn.x, 'button left edge inside the viewport').toBeGreaterThanOrEqual(0);
    expect(row.r, 'row never overflows the viewport').toBeLessThanOrEqual(vw);

    await page.locator('.oes-modal .ot-draft-toggle input[type="checkbox"]').first().click();
    await expect(page.locator('.oes-common-submit.draft-d-prefix').first()).toBeVisible();
    const btn2 = await box(page, '.oes-common-submit');
    expect(btn2.r, 'draft button inside the viewport').toBeLessThanOrEqual(vw);
    await expect(page.locator('.oes-common-actions').first()).toHaveCSS('flex-direction', 'column');
  });
});
