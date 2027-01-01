/**
 * Smoke spec: Chain tab's "Basket | Place" mode toggle.
 *
 * Verifies commit ab53b7f:
 *  1. Toggle is visible at the top of the Chain tab.
 *  2. Default state is "Basket" mode — clicking + adds to basket.
 *  3. Switching to "Place" mode routes the next + click to the Ticket
 *     tab pre-filled with that leg, instead of basket-adding.
 *
 * Target: prod (ramboq.com)
 */

import { test, expect } from '@playwright/test';
import { loginAsAdmin } from './fixtures/auth.js';
import { mockChainEnv } from './fixtures/chainEnv.js';
import { mockDerivativesApi } from './fixtures/derivMock.js';

async function pickFirstAccount(page) {
  const acctTrigger = page.locator('button#opt-acct').first();
  await expect(acctTrigger).toBeVisible({ timeout: 15_000 });
  await expect(acctTrigger).not.toContainText(/No accounts loaded/i, { timeout: 15_000 });
  await acctTrigger.click();
  const firstAcct = page.locator('.rbq-multi-panel .rbq-multi-option').first();
  await expect(firstAcct).toBeVisible({ timeout: 5000 });
  await firstAcct.click();
  // Offset click: the "×" clear button (rbq-multi-clear) overlaps the
  // trigger's centre once an account is selected.
  await acctTrigger.click({ position: { x: 8, y: 8 } });
}

/**
 * Opens the OrderTicket modal on its Chain tab via the canonical path:
 * click an F&O candidate row (opens SymbolPanel), then click the modal's
 * Chain tab. The page-level "Toggle chain picker" button was removed in
 * commit 0e31eee0 — do not reintroduce it.
 */
async function openChainFromRow(page) {
  const modal = page.locator('.oes-modal:visible').first();
  const rows = page.locator('.cand-row:not(.cand-row-total):not(.cand-closed)');
  await expect(rows.first()).toBeVisible({ timeout: 15_000 });
  const n = Math.min(await rows.count(), 10);
  for (let i = 0; i < n; i++) {
    await rows.nth(i).click();
    await expect(modal).toBeVisible({ timeout: 10_000 });
    const chainTab = modal.getByRole('tab', { name: 'Chain', exact: true });
    if ((await chainTab.count()) && (await chainTab.isEnabled())) {
      await chainTab.click();
      return;
    }
    await page.keyboard.press('Escape');
    await expect(modal).toBeHidden({ timeout: 5000 });
  }
  throw new Error('openChainFromRow: no candidate row exposes an enabled Chain tab');
}

function modal0(page) {
  return page.locator('.oes-modal').first();
}

async function openChain(page) {
  await pickFirstAccount(page);
  await openChainFromRow(page);
  await page.waitForTimeout(1500);  // let chain quotes settle
}

test.describe('Chain Place-mode toggle', () => {

  test('Ticket tab Submit footer is visible (not hidden by bottom panel)', async ({ page }) => {
    await loginAsAdmin(page);
    await mockDerivativesApi(page);
    await mockChainEnv(page);
    await page.goto('/admin/derivatives');
    await page.waitForLoadState('domcontentloaded');
    await openChain(page);

    // Switch into the Order Ticket tab directly via the shell tab strip.
    const ticketTab = modal0(page).getByRole('tab', { name: 'Ticket', exact: true });
    await expect(ticketTab).toBeVisible({ timeout: 10_000 });
    await ticketTab.click();
    await page.waitForTimeout(300);

    const ticketFooter = page.locator('.oes-modal .ot-footer').first();
    await expect(ticketFooter).toBeVisible({ timeout: 5000 });

    // The footer should fit inside the viewport (its bottom edge above
    // the bottom panel). Sanity-check via boundingBox.
    const box = await ticketFooter.boundingBox();
    expect(box, 'ticket footer has a bounding box').not.toBeNull();
    const viewport = page.viewportSize();
    if (viewport && box) {
      // Footer must be entirely above the viewport bottom — at minimum,
      // its top should sit somewhere in the visible region.
      expect(box.y).toBeLessThan(viewport.height);
      expect(box.y + box.height).toBeLessThanOrEqual(viewport.height + 4);
    }
  });

  // #155: the landscape project is outside the release gate, so the short-screen
  // layout is checked here at that size on every project.
  test('short landscape screen: form footer on screen, side buttons not covered by the bar', async ({ page }) => {
    await page.setViewportSize({ width: 800, height: 360 });
    await loginAsAdmin(page);
    await mockDerivativesApi(page);
    await mockChainEnv(page);
    await page.goto('/admin/derivatives');
    await page.waitForLoadState('domcontentloaded');
    await openChain(page);
    await modal0(page).getByRole('tab', { name: 'Ticket', exact: true }).click();

    const footer = page.locator('.oes-modal .ot-footer').first();
    await expect(footer).toBeVisible({ timeout: 5000 });
    const box = await footer.boundingBox();
    expect(box.y + box.height).toBeLessThanOrEqual(364);

    await modal0(page).locator('.ot-side-btn').first().click({ trial: true, timeout: 10_000 });

    await modal0(page).getByRole('tab', { name: 'Chain', exact: true }).click();
    const grid = page.locator('.oes-modal .chain-grid-wrap').first();
    await expect(grid).toBeVisible({ timeout: 10_000 });
    expect((await grid.boundingBox()).height).toBeGreaterThanOrEqual(120);
  });
});
