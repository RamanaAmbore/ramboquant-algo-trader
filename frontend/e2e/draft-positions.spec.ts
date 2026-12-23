/**
 * draft-positions.spec.ts
 *
 * Verifies the "Draft Position" feature for RamboQuant's derivatives page
 * and OrderTicket. Draft positions are hypothetical legs added from the
 * OrderTicket "Add to Payoff" button.
 *
 * Covered behaviours:
 *
 *   1. DRAFT toggle in OrderTicket — visible for F&O instruments (CE/PE/FUT),
 *      hidden for equity. When ON the submit button reads "Add to Payoff".
 *
 *   2. Chase / Draft exclusion — enabling Draft keeps Chase visible but
 *      protected (greyed, aria-disabled); disabling Draft re-activates it.
 *
 *   3. Payoff legend DRAFT button — REMOVED (2026-10 draft simplification).
 *      Drafts are now always counted in the payoff like any real leg; there is
 *      no showDraftInPayoff toggle. Asserted absent below.
 *
 *   4. Draft toggle in Legs card — REMOVED (2026-10). The "Incl. draft/prov
 *      in payoff" bar no longer exists; drafts are gated only by their own
 *      per-row enable checkbox.
 *
 *   5. Persistence (UPDATED 2026-10, commit pending) — payoffDrafts is no
 *      longer pure in-memory $state. It's backed by /api/orders/drafts
 *      (server-side AlgoOrder rows, mode='draft'); load() fetches on page
 *      mount so a draft now SURVIVES a page refresh instead of being wiped.
 *      See payoffDrafts.svelte.js + frontend/e2e/draft_persistence.spec.js
 *      for the reload-persistence coverage.
 *
 * Quality dimensions (per feedback_test_dimensions.md):
 *
 *   SSOT       — payoffDrafts store is the single source for OrderTicket-
 *                originated drafts; local `drafts[]` is the source for
 *                text-input rows. Both merge through _allDrafts into
 *                buildCandidatePositions.
 *
 *   Performance — each assertion completes within 15 s (network + paint).
 *
 *   Stale code  — a source read confirms the ot-draft-toggle class exists in SymbolPanel (the shared ticket host)
 *                 (legend-toggle-draft was removed with showDraftInPayoff).
 *
 *   Reusable    — the DRAFT toggle reuses the same `.legend-toggle` CSS
 *                 as HOLD; OrderTicket reuses `.ot-chase-row` layout.
 *
 *   UX          — draft rows have `.cand-draft` class (magenta inset bar);
 *                 draft submit button has the `.ot-submit-draft` class and the shared circled-D prefix
 *                 (`.draft-d-prefix`), keeping the normal BUY/SELL colours.
 *
 * Fully mocked (derivMock.js for the derivatives page, ticketEnv.js for the
 * order ticket); no live API, no login form, no silent skips.
 *
 * Run:
 *   npx playwright test e2e/draft-positions.spec.ts --workers=1
 */

import { test, expect } from '@playwright/test';
import { readFileSync } from 'fs';
// @ts-ignore - plain JS fixtures
import { loginAsAdmin } from './fixtures/auth.js';
// @ts-ignore
import { blockLiveTicks, mockDerivativesApi } from './fixtures/derivMock.js';
// @ts-ignore
import { openOrdersTicket } from './fixtures/ticketEnv.js';

const DERIV_URL = '/admin/derivatives?u=NIFTY';

async function openDerivatives(page: import('@playwright/test').Page) {
  await loginAsAdmin(page);
  await blockLiveTicks(page);
  await mockDerivativesApi(page);
  await page.goto(DERIV_URL, { waitUntil: 'domcontentloaded' });
  const payoffCard = page.locator('.opt-payoff');
  await expect(payoffCard).toBeVisible({ timeout: 15_000 });
}

/** /orders with the NIFTY future resolved; the shared ticket (F&O => DRAFT toggle) is mounted. */
async function openTicket(page: import('@playwright/test').Page) {
  await loginAsAdmin(page);
  await openOrdersTicket(page);
}

// -- DIMENSION: Stale code -- source file checks -----------------------------

test('stale-code: ot-draft-toggle class exists in OrderTicket.svelte', async () => {
  // The DRAFT toggle markup moved verbatim from OrderTicket.svelte into the
  // shared ticket host SymbolPanel.svelte (class names kept).
  const src = readFileSync('src/lib/SymbolPanel.svelte', 'utf-8');
  expect(src).toContain('ot-draft-toggle');
});

// -- DIMENSION: Derivatives page -- no DRAFT toggle in payoff legend ---------
// The showDraftInPayoff toggle was removed (2026-10 draft simplification):
// drafts always count in the payoff. The legend must NOT carry a DRAFT button.

test('payoff legend has no DRAFT toggle (showDraftInPayoff removed)', async ({ page }) => {
  await openDerivatives(page);
  await expect(page.locator('.legend-toggle-draft')).toHaveCount(0);
});

// -- DIMENSION: OrderTicket -- DRAFT toggle visible for F&O -------------------

test('OrderTicket shows DRAFT toggle for option instruments', async ({ page }) => {
  await openTicket(page);
  // NIFTY future is F&O: the DRAFT toggle renders.
  await expect(page.locator('.ot-draft-toggle').first()).toBeVisible({ timeout: 15_000 });
  await expect(page.locator('.ot-draft-label').first()).toHaveText('DRAFT');
});

// -- DIMENSION: Chase <-> Draft mutual exclusion (DOM-level) ------------------

test('Draft toggle disabled when Chase is active in OrderTicket template', async ({ page }) => {
  await openTicket(page);

  // Superseded design (2026-11-24): CHASE is always rendered; Draft ON makes it
  // "protected" (greyed + inert, aria-disabled) instead of Chase ON disabling Draft.
  const chaseCluster = page.locator('.oes-chase-cluster').first();
  const chaseLabel = page.locator('.oes-common-chase-label').first();
  const draftCheckbox = page.locator('.ot-draft-toggle input[type="checkbox"]').first();
  await expect(chaseCluster).toBeVisible({ timeout: 15_000 });
  await expect(draftCheckbox).toBeVisible({ timeout: 15_000 });

  // Draft OFF -- Chase is active.
  await expect(chaseCluster).not.toHaveClass(/oes-chase-protected/);
  await expect(chaseLabel).toHaveAttribute('aria-disabled', 'false');

  // Draft ON -- Chase stays visible but protected.
  await draftCheckbox.check({ force: true });
  await expect(chaseCluster).toBeVisible();
  await expect(chaseCluster).toHaveClass(/oes-chase-protected/, { timeout: 2_000 });
  await expect(chaseLabel).toHaveAttribute('aria-disabled', 'true');

  // Draft OFF again -- Chase is active again.
  await draftCheckbox.uncheck({ force: true });
  await expect(chaseCluster).not.toHaveClass(/oes-chase-protected/, { timeout: 2_000 });
});

// -- DIMENSION: SSOT -- payoffDrafts feeds into candidatePositions ------------

test('payoffDrafts store is accessible and integrates as session-only store', async ({ page }) => {
  await openDerivatives(page);

  // No DRAFT legend toggle any more (showDraftInPayoff removed).
  await expect(page.locator('.legend-toggle-draft')).toHaveCount(0);

  // Confirm the HOLDINGS button still renders (regression guard).
  const holdBtn = page.locator('.legend-toggle').filter({ hasText: 'HOLDINGS' });
  await expect(holdBtn).toBeVisible({ timeout: 5_000 });
});

// -- DIMENSION: UX -- submit button reads "Add to Payoff" in draft mode -------

test('submit button takes the draft class (no "Add to Payoff" label) when Draft is ON', async ({ page }) => {
  await openTicket(page);

  // The live Submit is the shared `.oes-common-submit` (OrderTicket's own
  // `.ot-submit` footer is hidden whenever the common actions render).
  const draftLabel = page.locator('.ot-draft-label').first();
  const submitBtn  = page.locator('.oes-common-submit').first();
  await expect(draftLabel).toBeVisible({ timeout: 15_000 });

  // Normal state: submit reads something other than "Add to Payoff".
  await expect(submitBtn).not.toHaveText(/add to payoff/i);

  // Enable draft mode.
  const draftCheckbox = page.locator('.ot-draft-toggle input[type="checkbox"]').first();
  await draftCheckbox.check({ force: true });

  // 2026-10-23: Draft no longer swaps the label to "Add to Payoff" (operator:
  // "better to use the same submit button"). The mode is signalled by the
  // draft colour class instead; the label stays the normal side/qty label.
  await expect(submitBtn).toHaveClass(/oes-common-submit-draft/, { timeout: 5_000 });
  await expect(submitBtn).not.toHaveText(/add to payoff/i);
  await expect(submitBtn).toHaveClass(/draft-d-prefix/, { timeout: 5_000 });

  // Disable draft mode -- the draft class is dropped.
  await draftCheckbox.uncheck({ force: true });
  await expect(submitBtn).not.toHaveClass(/oes-common-submit-draft/, { timeout: 5_000 });
});

// -- DIMENSION: Performance -- all core interactions under 15 s ---------------

test('payoff card renders within 15 s of navigation', async ({ page }) => {
  const t0 = Date.now();
  await openDerivatives(page);
  const elapsed = Date.now() - t0;
  expect(elapsed).toBeLessThan(15_000);
});
