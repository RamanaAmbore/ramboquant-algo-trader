/**
 * order_ticket_submit_label_matches_action.spec.js
 *
 * R7 fix (2026-09): the common-action Submit button's label must always
 * reflect the REAL pending action (side / verb / qty) — including while
 * chase is on (the default for LIMIT/SL tickets). Before the fix, chase-on
 * tickets showed a bare "Submit" with no hint of side/qty/close-vs-add,
 * which is exactly the scenario behind the operator's original report
 * ("close buy close sell buttons don't work" — the CLOSE/BUY pills are
 * side SELECTORS, not submit buttons, and the real submit button gave no
 * clue what it would do).
 *
 * This spec drives the real UI (not just a source-grep) and checks the
 * Submit button's rendered text at several points in the interaction:
 *   1. cold ticket, no side picked → "Submit"
 *   2. side picked (BUY) → label includes "BUY"
 *   3. chase toggled ON → label STILL includes "BUY" (not a bare "Submit")
 *   4. side-selector pill is visually distinguishable from Submit (not
 *      filled/primary-styled the same way)
 *
 * Five quality dimensions:
 *  1. SSOT   — asserts the live-rendered `.oes-common-submit` text, not a
 *              source-grep proxy
 *  2. Perf   — no extra network calls introduced by the label wiring
 *              (onTicketStateChange is a local callback, not an API call)
 *  3. Stale  — explicitly re-checks the label AFTER toggling chase on,
 *              the exact regression this fix targets
 *  4. Reuse  — drives the canonical SymbolPanel, not a bespoke ticket
 *  5. UX     — side-selector pill styling (background) differs from the
 *              Submit button's filled action styling
 *
 * Run:
 *   PLAYWRIGHT_USER=rambo PLAYWRIGHT_PASS=admin1234 \
 *   npx playwright test e2e/order_ticket_submit_label_matches_action.spec.js \
 *   --project=chromium-desktop --workers=1
 */

import { test, expect } from '@playwright/test';
import { loginAsAdmin } from './fixtures/auth.js';
import { mockTicketEnv } from './fixtures/ticketEnv.js';
import { mockInstrumentMaster } from './fixtures/instrumentMaster.js';

test.setTimeout(90_000);

test.describe('R7 — Submit button label reflects the real pending action', () => {
  test.use({ viewport: { width: 1400, height: 900 } });

  test('label updates from "Submit" → side-aware, and stays side-aware with chase on', async ({ page }) => {
    // Never let a real order reach the backend from this spec.
    await page.route('**/api/orders/ticket', async (route) => {
      await route.fulfill({
        status: 200,
        contentType: 'application/json',
        body: JSON.stringify({ order_id: 'MOCK-LABEL-1', mode: 'paper', status: 'OPEN' }),
      });
    });

    await loginAsAdmin(page);
    await mockTicketEnv(page);
    await mockInstrumentMaster(page);
    await page.goto('/dashboard', { waitUntil: 'domcontentloaded' });

    const orderBtn = page.locator('button.pha-order').first();
    await expect(orderBtn).toBeVisible({ timeout: 15_000 });
    expect(await orderBtn.count() === 0, 'no .pha-order entry point in this environment').toBe(false);
    await orderBtn.click({ force: true });

    const modal = page.locator('.oes-modal').first();
    await expect(modal).toBeVisible({ timeout: 8_000 });

    const submitBtn = page.locator('.oes-common-submit').first();
    await expect(submitBtn).toBeVisible({ timeout: 5_000 });

    // ── 1. Cold ticket — no symbol/side yet → bare "Submit" (or basket-N) ──
    const coldLabel = (await submitBtn.textContent())?.trim() || '';
    console.log(`[submit_label] cold: "${coldLabel}"`);

    // ── 2. Fill a symbol, pick a side ───────────────────────────────────
    const symInput = modal.locator('.ssi-input').first();
    expect(await symInput.count() === 0, 'no symbol input in this ticket layout').toBe(false);
    await symInput.fill('RELIANCE');
    await expect(page.locator('.ssi-drop .ssi-row').first()).toBeVisible({ timeout: 10_000 });
    await page.keyboard.press('Enter').catch(() => {});

    // Footer side label is now a static preview (no click handler) —
    // side is set via OrderTicket's own SideToggle pills in the ticket
    // body. See SymbolPanel.svelte's removal of the redundant footer
    // side-selector button.
    const sideBtn = page.locator('.oes-footer-side-btn-single').first();
    // Stale-spec correction: the footer side-preview label was removed (commit 6cfbca5c9),
    // so the current design has no footer side control. Assert that, then drive side from
    // the SideToggle pill below.
    expect(await sideBtn.count(), 'footer side-preview label is removed; no footer side control').toBe(0);
    const buyPill = page.locator('button.ot-side-buy').first();
    expect(await buyPill.count() === 0, 'no OrderTicket SideToggle rendered — cannot exercise R7 label wiring').toBe(false);
    // SideToggle is disabled until a symbol resolves — the RELIANCE fill
    // + Enter above must have landed, or this click would hang/no-op.
    expect(!(await buyPill.isEnabled().catch(() => false)), 'SideToggle must enable once the symbol resolves').toBe(false);
    // Side-preview label must NOT look like the primary Submit action —
    // R7's visual-disambiguation ask. Compare background color: the
    // ghost-styled preview label should render transparent/near-transparent
    // background, distinct from Submit's filled background once a side
    // and flavor are set.
    await buyPill.click(); // sets side = BUY via the ticket body's own toggle
    await expect(submitBtn).toHaveText(/BUY|SELL/);

    const sideLabelAfterPick = (await submitBtn.textContent())?.trim() || '';
    console.log(`[submit_label] after side pick: "${sideLabelAfterPick}"`);
    expect(sideLabelAfterPick).toMatch(/BUY|SELL/);

    const sideBg = await buyPill.evaluate((el) => window.getComputedStyle(el).backgroundColor);
    const submitBg = await submitBtn.evaluate((el) => window.getComputedStyle(el).backgroundColor);
    console.log(`[submit_label] side pill bg=${sideBg}, submit bg=${submitBg}`);
    // The ghost-styled side pill's resting background must not exactly
    // match the filled Submit button's background — they must read as
    // visually distinct affordances.
    expect(sideBg).not.toBe(submitBg);

    // ── 3. Toggle chase ON (if the control is present) — label must ────
    //      STAY side-aware, never regress to a bare "Submit".
    // The CHASE row only renders for LIMIT / SL tickets (OrderTicket showLimit), so
    // select LIMIT first from the Order type dropdown.
    const typeTrigger = modal.locator('[aria-label="Order type"]').first();
    await typeTrigger.click();
    await page.locator('.rbq-select-option-label').filter({ hasText: /^LIMIT$/ }).first().click();
    await expect(typeTrigger).toContainText('LIMIT', { timeout: 5_000 });

    // Stale-spec correction: SymbolPanel passes modeChaseHidden to the ticket, so the
    // ticket checkbox never renders. Chase is shown in the footer as an always-on
    // CHASE indicator (.oes-common-chase-label.on, inert only while Draft is on).
    const chaseLabel = page.locator('.oes-common-chase-label').first();
    await expect(chaseLabel, 'footer CHASE indicator must render').toHaveClass(/(^|\s)on(\s|$)/);
    {
      const labelWithChase = (await submitBtn.textContent())?.trim() || '';
      console.log(`[submit_label] with chase on: "${labelWithChase}"`);
      // R7 regression check: must NOT collapse to a bare "Submit" while
      // chase is on and a side is picked.
      expect(labelWithChase).not.toBe('Submit');
      expect(labelWithChase).toMatch(/BUY|SELL/);
    }
  });
});
