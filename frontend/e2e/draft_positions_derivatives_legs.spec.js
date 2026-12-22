/**
 * draft_positions_derivatives_legs.spec.js
 *
 * 2026-10-21 — draft positions on the derivatives page's Legs grid. Gesture
 * updated 2026-10-22 (context-menu unification): right-click / long-press on
 * a draft leg now OPENS THE UNIFIED SymbolContextMenu instead of toggling
 * selection directly — "Select for clear" is a menu item inside it.
 *   C. Right-click / long-press opens the unified menu; its "Select for
 *      clear" item enters selection (no checkbox). The "Clear Selected
 *      Drafts (N)" and ✕ Cancel buttons are absent at 0 selected, appear
 *      once selection starts; Clear removes exactly the selected ids
 *      (one DELETE each) and unselected drafts survive; Cancel issues no DELETE.
 *   D. Click-to-promote: clicking a draft row body (not its checkbox) opens
 *      the SymbolPanel ticket restricted to Ticket + Chart tabs, nothing is
 *      sent to the broker until Submit, and a confirmed paper/live submit
 *      removes the originating draft.
 *
 * All /api/orders/drafts traffic goes through fixtures/draftsMock.js.
 */

import { test, expect } from '@playwright/test';
import { loginAsAdmin } from './fixtures/auth.js';
import { mockDrafts, draftInstrumentItems, futSymbol, monthAbbr, yearSuffix } from './fixtures/draftsMock.js';
import { mockDerivativesApi } from './fixtures/derivMock.js';
import { mockTicketEnv } from './fixtures/ticketEnv.js';

// Both drafts sit on NIFTY. The Legs grid lists only the selected underlying's
// candidates, and `?u=` seeds that selection on mount. Drafts are also dropped
// from candidates until getInstrument() resolves them (buildCandidatePositions),
// so every wait here allows for the slow dev instrument master.
const DERIV = '/admin/derivatives?u=NIFTY';
const ROWS = [
  { id: 9001, symbol: futSymbol('NIFTY', 1), exchange: 'NFO', transaction_type: 'BUY',
    quantity: 75, initial_price: 25000, account: 'ZG0790' },
  { id: 9002, symbol: futSymbol('NIFTY', 2), exchange: 'NFO', transaction_type: 'SELL',
    quantity: 75, initial_price: 25200, account: 'ZG0790' },
];
// Expiry tags and symbols come from the fixture month helpers, so the spec never
// goes stale when the calendar rolls past a hardcoded month.
const TAG_A = `${monthAbbr(1)}${yearSuffix(1)}`;
const TAG_B = `${monthAbbr(2)}${yearSuffix(2)}`;
const LEG_WAIT = 200_000;

/** Legs-grid draft row by expiry tag (TAG_A -> 9001, TAG_B -> 9002). */
function draftLeg(page, expiryTag) {
  return page.locator('.cand-row.cand-draft', { hasText: expiryTag }).first();
}

/**
 * Right-click a draft leg, wait for the unified SymbolContextMenu to open,
 * and click its "Select for clear" item — the 2026-10-22 replacement for
 * the old direct-toggle gesture.
 */
async function selectDraftViaMenu(page, leg) {
  await leg.click({ button: 'right' });
  const menu = page.locator('.scm-menu');
  await expect(menu).toBeVisible({ timeout: 10_000 });
  await menu.locator('[data-action="select-draft"]').click();
}

test.describe('Derivatives Legs — select and clear drafts', () => {
  test('C: header button counts only checked draft legs and removes exactly those', async ({ page }) => {
    test.setTimeout(260_000);
    await loginAsAdmin(page);
    // Draft rows render only once the instrument master resolves their futures.
    await mockDerivativesApi(page, { items: draftInstrumentItems(ROWS) });
    await mockTicketEnv(page);
    const state = await mockDrafts(page, ROWS);
    await page.goto(DERIV, { waitUntil: 'domcontentloaded', timeout: 30_000 });

    const clearBtn = page.locator('.legs-clear-drafts-btn');
    const cancelBtn = page.locator('.legs-draft-cancel-btn');
    await expect(draftLeg(page, TAG_A), `${TAG_A} draft leg`).toBeVisible({ timeout: 150_000 });

    // Nothing selected: both controls absent from the DOM, not merely disabled.
    await expect(clearBtn).toHaveCount(0);
    await expect(cancelBtn).toHaveCount(0);
    await expect(page.locator('.cand-draft-select')).toHaveCount(0);

    // Right-click the OCT26 draft leg: opens the unified menu, selects nothing yet.
    await draftLeg(page, TAG_A).click({ button: 'right' });
    const menu = page.locator('.scm-menu');
    await expect(menu).toBeVisible({ timeout: 10_000 });
    await expect(clearBtn).toHaveCount(0);
    // Draft-only menu: Promote to real + Select for clear, no Close/Place order.
    await expect(menu.locator('[data-action="promote"]')).toBeVisible();
    await expect(menu.locator('[data-action="select-draft"]')).toBeVisible();
    await expect(menu.locator('[data-action="place-order"]')).toHaveCount(0);
    await expect(menu.locator('[data-action="close"]')).toHaveCount(0);

    // "Select for clear" is what actually enters selection.
    await menu.locator('[data-action="select-draft"]').click();
    await expect(menu).toHaveCount(0);
    await expect(clearBtn).toBeVisible({ timeout: 10_000 });
    await expect(clearBtn).toHaveText(/Clear Selected Drafts \(1\)/);
    await expect(cancelBtn).toBeVisible();
    await expect(draftLeg(page, TAG_A)).toHaveClass(/cand-draft-selected/);

    await clearBtn.click();
    await expect.poll(() => state.calls.filter((c) => c.method === 'DELETE').map((c) => c.id), { timeout: 15_000 })
      .toEqual([9001]);
    // Unselected NOV26 draft survives; the selected OCT26 one is gone.
    await expect(draftLeg(page, TAG_B)).toBeVisible();
    await expect(page.locator('.cand-row.cand-draft', { hasText: TAG_A })).toHaveCount(0, { timeout: 15_000 });
    await expect(clearBtn).toHaveCount(0);
  });

  test('C2: Cancel (✕) empties the selection without issuing any DELETE', async ({ page }) => {
    test.setTimeout(260_000);
    await loginAsAdmin(page);
    // Draft rows render only once the instrument master resolves their futures.
    await mockDerivativesApi(page, { items: draftInstrumentItems(ROWS) });
    await mockTicketEnv(page);
    const state = await mockDrafts(page, ROWS);
    await page.goto(DERIV, { waitUntil: 'domcontentloaded', timeout: 30_000 });

    await expect(draftLeg(page, TAG_A), `${TAG_A} draft leg`).toBeVisible({ timeout: 150_000 });
    const clearBtn = page.locator('.legs-clear-drafts-btn');
    const cancelBtn = page.locator('.legs-draft-cancel-btn');

    await selectDraftViaMenu(page, draftLeg(page, TAG_A));
    await expect(clearBtn).toHaveText(/Clear Selected Drafts \(1\)/);

    await cancelBtn.click();
    await expect(clearBtn).toHaveCount(0);
    await expect(cancelBtn).toHaveCount(0);
    await expect(page.locator('.cand-row.cand-draft-selected')).toHaveCount(0);
    // Both drafts still rendered, and no DELETE went out.
    await expect(draftLeg(page, TAG_A)).toBeVisible();
    await expect(draftLeg(page, TAG_B)).toBeVisible();
    expect(state.calls.filter((c) => c.method === 'DELETE')).toHaveLength(0);
  });
});

test.describe('Derivatives Legs — click-to-promote a draft', () => {
  test('D: draft leg click opens Ticket+Chart only, sends nothing until Submit, and removes the draft after a confirmed submit', async ({ page }) => {
    // Opening the ticket waits on the instrument master, which is slow on dev
    // (see draft_positions_pulse.spec.js D) — same headroom here.
    test.setTimeout(240_000);
    await loginAsAdmin(page);
    // Draft rows render only once the instrument master resolves their futures.
    await mockDerivativesApi(page, { items: draftInstrumentItems(ROWS) });
    await mockTicketEnv(page);
    const state = await mockDrafts(page, ROWS);
    const ticketCalls = [];
    await page.route('**/api/orders/ticket', async (route) => {
      ticketCalls.push(route.request().postDataJSON());
      await route.fulfill({
        status: 200, contentType: 'application/json',
        body: JSON.stringify({ status: 'ok', order_id: 1 }),
      });
    });
    // Mock execution mode as paper so the pre-existing "Engine is idle —
    // pick PAPER/SIM/REPLAY" guard doesn't block Submit from ever reaching
    // the ticket endpoint (same pattern as draft_positions_pulse.spec.js D).
    await page.route('**/api/admin/execution/mode', (route) => {
      route.fulfill({
        status: 200, contentType: 'application/json',
        body: JSON.stringify({ mode: 'paper', paper_trading_mode: true, dev_active: true }),
      });
    });
    await page.goto(DERIV, { waitUntil: 'domcontentloaded', timeout: 30_000 });

    const leg = draftLeg(page, TAG_A);
    await expect(leg, `${TAG_A} draft leg`).toBeVisible({ timeout: 150_000 });
    // Click the row body (symbol text), not the checkbox or the × button.
    await leg.getByText(new RegExp(TAG_A)).first().click();

    const modal = page.locator('.oes-modal').first();
    await expect(modal).toBeVisible({ timeout: 15_000 });

    const labels = (await page.getByRole('tab').allTextContents())
      .map((t) => t.trim().toLowerCase().replace(/\s+\d+$/, ''));
    expect(labels).toEqual(expect.arrayContaining(['ticket', 'chart']));
    expect(labels).not.toContain('chain');
    expect(labels).not.toContain('cli');

    expect(ticketCalls).toHaveLength(0);

    const submit = modal.locator('.oes-common-submit').first();
    await expect(submit).toBeEnabled({ timeout: 15_000 });
    await submit.click();

    await expect.poll(() => ticketCalls.length, { timeout: 15_000 }).toBe(1);
    // derivatives onTicketSubmit -> removeDraft('pd_9001') -> payoffDrafts.remove(9001).
    await expect.poll(() => state.calls.filter((c) => c.method === 'DELETE').map((c) => c.id), { timeout: 15_000 })
      .toEqual([9001]);
    await expect(page.locator('.cand-row.cand-draft', { hasText: TAG_A })).toHaveCount(0, { timeout: 15_000 });
  });
});
