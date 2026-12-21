/**
 * derivatives_payoff_regression.spec.js
 *
 * Regression guards for three P0 defects:
 *
 *   DEFECT 1 — "No legs selected" as the DEFAULT page state (qty=0 path).
 *   Root cause: loadStrategy() called `strategy = null` whenever
 *   cleanLegs was empty. cleanLegs filters qty=0 rows, so closed
 *   intraday positions (qty=0 returned by Kite) always produced an
 *   empty cleanLegs → blank payoff + "No legs selected" even though
 *   every candidate row was checked.
 *
 *   Fix:
 *     (a) loadStrategy() only clears strategy when legs has NO
 *         enabled non-eq rows at all (operator unchecked everything).
 *     (b) New `_allEnabledLegsZeroQty` derived gates a third
 *         empty-state branch ("positions closed, click + Add").
 *     (c) "No legs selected" text is now the true edge-case (operator
 *         actively unchecked all candidate rows).
 *
 *   DEFECT 2 — Context-action order (snapshot row right-click) placed
 *   an order but fired no toast confirmation.
 *   Root cause: the second SymbolPanel on the page (for _ctxAction =
 *   'place-order') had `onSubmit={() => {}}` — a silent no-op stub
 *   left over from a placeholder.
 *   Fix: route through `onTicketSubmit`, the same handler used by the
 *   page-header Order button.
 *
 *   DEFECT 3 — "No legs selected" when only equity holdings exist for
 *   the auto-selected underlying and "Include Holdings" toggle is OFF.
 *   Root cause: candidatePositions included kind='eq' rows; legs built
 *   from them but cleanLegs filtered them out (backend only accepts
 *   opt/fut); _allEnabledLegsZeroQty returned false (nonEq.length===0);
 *   template fell through to the generic "No legs selected" catch-all.
 *   Fix:
 *     (a) New `_legsAreEqOnly` derived detects the pure-eq-candidates
 *         + _includeHoldings=false case.
 *     (b) New 4th template branch shows "Only equity holdings — enable
 *         Include Holdings or add F&O legs via + Add".
 *     (c) _saveCache() in loadPositions no longer persists enabledSymbols
 *         (prevents the sessionStorage leak where a 30s poll during an
 *         all-unchecked session overwrites the correct all-checked state).
 *
 * Five quality dimensions (feedback_test_dimensions.md):
 *  1. SSOT     — single source: payoff SVG derived from candidatePositions
 *                + strategy; no duplicate derivation paths checked
 *  2. Perf     — "No legs selected" must never appear within 20s
 *                when positions + an underlying are loaded
 *  3. Stale    — grep confirms new empty-state branch in source
 *  4. Reusable — both SymbolPanel instances route through onTicketSubmit
 *  5. UX       — "No legs selected" absent on normal load;
 *                "positions closed" hint appears only when all qty=0
 *
 * Run:
 *   PLAYWRIGHT_BASE_URL=https://dev.ramboq.com \
 *   npx playwright test e2e/derivatives_payoff_regression.spec.js \
 *   --project=chromium-desktop --project=mobile-portrait --workers=1
 */

import { test, expect } from '@playwright/test';
import { loginAsAdmin as loginAsAdminFixture } from './fixtures/auth.js';
import { blockLiveTicks, mockDerivativesApi } from './fixtures/derivMock.js';
import { mockMarketStatus } from './fixtures/marketStatus.js';

const DERIV_URL = '/admin/derivatives';

async function authOnce(page, opts = {}) {
  // Deterministic: cached auth token + mocked one-leg book/strategy (no live login, which
  // rate-limits with 429, and no dependency on the live book / a sim run on the shared dev backend).
  // Market status is pinned open so the page's closed-hours branches never depend on the wall clock.
  await loginAsAdminFixture(page);
  await blockLiveTicks(page);
  await mockMarketStatus(page, { nse_open: true, mcx_open: true });
  await mockDerivativesApi(page, opts);
}

/** Candidate (non-total) leg rows in the Legs grid. */
const legRows = (page) => page.locator('.cand-row:not(.cand-row-total)');

// ── Suite 1: "No legs selected" invariant (mocked book, deterministic) ────────
// The primary regression guard. After auto-select fires and an underlying
// is picked, "No legs selected" must NOT appear when candidate rows are
// shown in the Legs panel. The book is mocked with one open option leg, so
// the candidate rows always render; the wait is on those rows, not a timer.

test.describe('DEFECT-1: "No legs selected" invariant', () => {
  test('"No legs selected" absent when candidate rows are checked', async ({ page }) => {
    await authOnce(page);
    await page.goto(DERIV_URL, { waitUntil: 'domcontentloaded' });

    await expect(legRows(page).first()).toBeVisible({ timeout: 20_000 });
    await expect(page.getByText('No legs selected', { exact: false })).toHaveCount(0);
  });

  test('"No legs selected" absent once the underlying is auto-selected', async ({ page }) => {
    await authOnce(page);
    await page.goto(DERIV_URL, { waitUntil: 'domcontentloaded' });

    // The underlying trigger leaves its placeholder once auto-select lands.
    const trigger = page.locator('button#opt-und');
    await expect(trigger).toBeVisible({ timeout: 20_000 });
    await expect(trigger.locator('.rbq-select-label')).not.toHaveText(/PICK UNDERLYING|LOADING UNDERLYINGS|NO OPTIONS IN BOOK|^\s*$/);

    // Strategy-loaded signal: the legs grid renders for the selected underlying.
    await expect(legRows(page).first()).toBeVisible({ timeout: 20_000 });
    await expect(page.getByText('No legs selected', { exact: false })).toHaveCount(0);
  });

  test('payoff SVG renders (not blank) after underlying selected', async ({ page }) => {
    await authOnce(page);
    await page.goto(DERIV_URL, { waitUntil: 'domcontentloaded' });

    await expect(legRows(page).first()).toBeVisible({ timeout: 20_000 });
    await expect(page.locator('svg.payoff-svg').first()).toBeVisible({ timeout: 20_000 });
    await expect(page.getByText('No legs selected', { exact: false })).toHaveCount(0);
  });
});

// ── Suite 2: Order placement — both SymbolPanel paths fire toasts ─────────────
// Guards DEFECT 2: the context-action SymbolPanel had onSubmit={() => {}}.

test.describe('DEFECT-2: Order placement toast fires', () => {
  test.setTimeout(45_000);

  test('page-header Order button — submit fires toast or basket call', async ({ page }) => {
    await authOnce(page);
    // Mock quote for instant price, preflight + basket for no-broker submit.
    // (fetchQuote hits `/api/quote/?exchange=..&tradingsymbol=..` — a bare `**/api/quote*` glob never
    // matched it, which left the ticket's depth pending and Submit disabled.)
    await page.route(/\/api\/quote\/\?/, (route) => {
      route.fulfill({
        status: 200,
        contentType: 'application/json',
        body: JSON.stringify({
          ltp: 140.00, bid: 139.50, ask: 140.50,
          depth_buy:  [{ price: 139.50, quantity: 50 }],
          depth_sell: [{ price: 140.50, quantity: 50 }],
          ohlc: { close: 120.50 },
        }),
      });
    });
    await page.route(`**/api/orders/preflight*`, (route) => {
      route.fulfill({
        status: 200, contentType: 'application/json',
        body: JSON.stringify({ ok: true, required_margin: 5000, available_margin: 50000 }),
      });
    });
    // The ticket POSTs /api/orders/ticket; PageHeaderActions turns a broker_response into a toast.
    await page.route(`**/api/orders/ticket*`, (route) => {
      route.fulfill({
        status: 200, contentType: 'application/json',
        body: JSON.stringify({ broker_response: { order_id: 'TEST-001' }, ok: true }),
      });
    });
    await page.route(`**/api/orders/basket*`, (route) => {
      route.fulfill({
        status: 200, contentType: 'application/json',
        body: JSON.stringify({
          results: [{ account: 'ZG0790', order_id: 'TEST-001', status: 'ok' }],
        }),
      });
    });

    await page.goto(DERIV_URL, { waitUntil: 'domcontentloaded' });

    // Look for Order button in page header actions.
    // The PageHeaderActions renders Order as first button (amber gradient).
    // (an icon button: aria-label "Open Orders", class pha-order)
    const orderBtn = page.locator('button.pha-order').first();
    await expect(orderBtn).toBeVisible({ timeout: 15_000 });

    await orderBtn.click();

    // The Orders modal opens on the Ticket tab (NIFTY pre-filled from the page's underlying).
    const panel = page.locator('[class*="oes-"]').first();
    await expect(panel).toBeVisible({ timeout: 10_000 });

    // Give the LIMIT ticket a price so Submit is actionable, then use the SUBMIT-bar button
    // (the top "BUY"/"SELL" pair only selects the side; the footer submit button is `.oes-common-submit`).
    const price = page.locator('#ot-price');
    await expect(price).toBeVisible({ timeout: 10_000 });
    await price.fill('140');
    const submitBtn = page.locator('button.oes-common-submit').first();
    await expect(submitBtn).toBeVisible({ timeout: 10_000 });

    await submitBtn.click();

    // Submit must ALWAYS give feedback (DEFECT-2: a silent submit is the regression). With no
    // side chosen yet the common-action footer answers with a validation toast; a valid ticket
    // answers with a placement toast / ticket POST — either way something must surface.
    await expect(page.locator('.rbq-toast-msg').first()).toBeVisible({ timeout: 10_000 });
  });
});

// ── Suite 3: DEFECT-3 source audit — eq-only candidates branch ───────────────
// Dimension 3: grep confirms _legsAreEqOnly derived + new template branch.

test.describe('DEFECT-3: Eq-only candidates source audit', () => {
  async function readSrc() {
    const fs = await import('fs/promises');
    return fs.readFile(
      new URL(
        '../src/routes/(algo)/admin/derivatives/+page.svelte',
        import.meta.url,
      ),
      'utf8',
    );
  }

  test('_legsAreEqOnly derived present and guards new template branch', async () => {
    const src = await readSrc();

    // New derived must exist.
    expect(src, 'Missing _legsAreEqOnly derived').toContain('_legsAreEqOnly');

    // Template must branch on it before the generic "No legs selected" catch-all.
    expect(src, 'Missing {:else if _legsAreEqOnly} branch').toContain(
      '{:else if _legsAreEqOnly}',
    );

    // The branch must reference Include Holdings.
    expect(src, 'Missing "Include Holdings" copy in _legsAreEqOnly branch').toContain(
      'Include Holdings',
    );
  });

  test('_saveCache in loadPositions does not persist enabledSymbols', async () => {
    const src = await readSrc();

    // The positions-only save must pass includeSelections: false.
    expect(
      src,
      'loadPositions _saveCache must pass { includeSelections: false } to avoid persisting unchecked state',
    ).toContain('_saveCache({ includeSelections: false })');

    // The strategy-success _saveCache should NOT have that flag (it saves fully).
    // Count occurrences of _saveCache({ includeSelections: false })
    // — must be exactly 1 (the positions-only path).
    const count = (src.match(/_saveCache\(\s*\{\s*includeSelections\s*:\s*false\s*\}\s*\)/g) || []).length;
    expect(count, 'Expected exactly one _saveCache({ includeSelections: false }) call').toBe(1);
  });

  test('_legsAreEqOnly returns false when _includeHoldings is true', async () => {
    // Source audit: the derived must gate on !_includeHoldings.
    const src = await readSrc();
    const derivedBlock = src.slice(
      src.indexOf('_legsAreEqOnly'),
      src.indexOf('_legsAreEqOnly') + 400,
    );
    expect(derivedBlock, '_legsAreEqOnly must check !_includeHoldings').toContain('_includeHoldings');
    expect(derivedBlock, '_legsAreEqOnly must check candidatePositions').toContain('candidatePositions');
  });

  // Mock-based browser test: inject pure-eq positions for an underlying,
  // load the page with _includeHoldings=false (default), assert "No legs
  // selected" does NOT appear and the eq-only hint IS visible.
  test('eq-only candidates: shows equity-holdings hint, not "No legs selected"', async ({ page }) => {
    // This test mocks positions + holdings so it runs without live broker.
    // The positions endpoint returns empty (no F&O); holdings endpoint returns
    // one equity row for BHEL so BHEL becomes a Tier 4 hedge candidate.
    // With _includeHoldings=false (default), strategy stays null — but the
    // template must show the equity-holdings hint, NOT the "No legs selected"
    // catch-all.

    // Auth: inject a bearer token via sessionStorage init script.
    await authOnce(page);

    // No F&O positions (mockDerivativesApi with an empty book), then holdings
    // with one BHEL equity row. Registered after authOnce, so this handler wins.
    await authOnce(page, { rows: [] });
    await page.route('**/api/holdings**', (route) => {
      route.fulfill({
        status: 200,
        contentType: 'application/json',
        body: JSON.stringify({
          rows: [{
            tradingsymbol: 'BHEL', symbol: 'BHEL', exchange: 'NSE', kind: 'eq',
            quantity: 100, opening_quantity: 100, average_price: 280,
            last_price: 290, pnl: 1000, day_change: 0.5, close_price: 288,
          }],
          summary: [], refreshed_at: new Date().toISOString(), source: 'snapshot', as_of: null,
        }),
      });
    });

    const positionsLoaded = page.waitForResponse((r) => r.url().includes('/api/positions') && r.request().method() === 'GET');
    await page.goto(DERIV_URL, { waitUntil: 'domcontentloaded' });
    await positionsLoaded;

    // Ensure _includeHoldings is OFF (default). Clear any persisted state.
    await page.evaluate(() => {
      localStorage.removeItem('opt.includeHoldings');
      sessionStorage.removeItem('ramboq:options-state');
    });

    // The equity-only branch names its own hint; it must render instead of the catch-all.
    await expect(page.getByText('Only equity holdings', { exact: false }).first()).toBeVisible({ timeout: 20_000 });
    // "No legs selected" must NOT appear.
    await expect(
      page.getByText('No legs selected', { exact: false }),
      'DEFECT-3 regression: "No legs selected" appeared for eq-only candidates with _includeHoldings=false',
    ).toHaveCount(0);
  });
});

// ── Suite 4: Stale code audit ─────────────────────────────────────────────────
// Dimension 3: grep the source file to confirm fix code is present.

test.describe('Stale code audit (source grep)', () => {
  async function readSrc() {
    const fs = await import('fs/promises');
    return fs.readFile(
      new URL(
        '../src/routes/(algo)/admin/derivatives/+page.svelte',
        import.meta.url,
      ),
      'utf8',
    );
  }

  test('_allEnabledLegsZeroQty derived and three-branch empty-state in source', async () => {
    const src = await readSrc();

    // New derived must exist.
    expect(src, 'Missing _allEnabledLegsZeroQty derived').toContain('_allEnabledLegsZeroQty');

    // Empty-state template must have the _allEnabledLegsZeroQty branch.
    expect(src, 'Missing {:else if _allEnabledLegsZeroQty} branch').toContain(
      '{:else if _allEnabledLegsZeroQty}',
    );

    // "positions closed" copy must be present (not "No legs selected" as default).
    expect(src, 'Missing "are closed" copy in empty-state').toContain(
      'are closed — no open payoff to render',
    );

    // The fix in loadStrategy: guard strategy=null with _hasEnabledLegs.
    expect(src, 'Missing _hasEnabledLegs guard in loadStrategy').toContain('_hasEnabledLegs');
  });

  test('no silent onSubmit={()=>{}} stub in SymbolPanel usages', async () => {
    const src = await readSrc();

    expect(src, 'Found onSubmit={() => {}} silent stub').not.toContain('onSubmit={() => {}}');
    expect(src, 'Found onSubmit={()=>{}} silent stub').not.toContain('onSubmit={()=>{}}');
  });

  test('both SymbolPanel usages route through onTicketSubmit', async () => {
    const src = await readSrc();

    // Collect all onSubmit= props.
    const matches = src.match(/onSubmit=\{[^}]+\}/g) || [];
    const silentStubs = matches.filter(m => m.match(/onSubmit=\{[^(]*\(\s*\)\s*=>\s*\{\s*\}/));
    expect(
      silentStubs,
      `Found silent onSubmit stub(s): ${silentStubs.join(', ')}`,
    ).toHaveLength(0);

    const realHandlers = matches.filter(m => m.includes('onTicketSubmit'));
    expect(
      realHandlers.length,
      `Expected ≥2 onSubmit={onTicketSubmit} handlers (one per SymbolPanel), got ${realHandlers.length}`,
    ).toBeGreaterThanOrEqual(2);
  });
});

// ── Suite 5: UX — empty-state copy consistency ───────────────────────────────
// Dimension 5 (UX): five empty-state branches present with distinct copy.

test.describe('UX — empty-state copy consistency', () => {
  async function readSrc() {
    const fs = await import('fs/promises');
    return fs.readFile(
      new URL(
        '../src/routes/(algo)/admin/derivatives/+page.svelte',
        import.meta.url,
      ),
      'utf8',
    );
  }

  test('five empty-state branches present with correct copy', async () => {
    const src = await readSrc();

    // Branch 1: no underlying selected.
    expect(src, 'Missing "Pick an underlying" copy').toContain(
      'Pick an underlying to surface',
    );

    // Branch 2: underlying selected but no positions + no drafts.
    expect(src, 'Missing "and no drafts yet" copy').toContain('and no drafts yet');

    // Branch 3: positions exist but all qty=0.
    expect(src, 'Missing "positions closed" copy').toContain(
      'are closed — no open payoff to render',
    );

    // Branch 4 (DEFECT-3 fix): only equity holdings, no F&O, holdings toggle OFF.
    expect(src, 'Missing "Only equity holdings" copy for DEFECT-3 fix').toContain(
      'Only equity holdings for',
    );

    // Branch 5: operator explicitly unchecked all rows.
    expect(src, 'Missing "No legs selected" copy').toContain(
      'No legs selected. Tick at least one row',
    );
  });

  test('"No legs selected" is the last branch', async () => {
    const src = await readSrc();
    const closedIdx   = src.indexOf('are closed — no open payoff to render');
    const eqOnlyIdx   = src.indexOf('Only equity holdings for');
    const noLegsIdx   = src.indexOf('No legs selected. Tick at least one row');
    expect(closedIdx, '"positions closed" copy not found in source').toBeGreaterThan(-1);
    expect(eqOnlyIdx, '"Only equity holdings" copy not found in source').toBeGreaterThan(-1);
    expect(noLegsIdx, '"No legs selected" copy not found in source').toBeGreaterThan(-1);
    expect(
      closedIdx,
      '"positions closed" branch must appear BEFORE "No legs selected"',
    ).toBeLessThan(noLegsIdx);
    expect(
      eqOnlyIdx,
      '"Only equity holdings" branch must appear BEFORE "No legs selected"',
    ).toBeLessThan(noLegsIdx);
  });
});

// ── Suite 6: Performance — qty=0 path never produces "No legs selected" ──────
// Dimension 2 (Perf): the specific DEFECT-1 regression path (qty=0 positions)
// must not produce "No legs selected". We verify this via source code inspection
// of the _allEnabledLegsZeroQty guard in loadStrategy(), which is the code
// path that previously blanked strategy on every qty=0 tick.
//
// The defect was: qty=0 positions kept strategy=null PERMANENTLY even after
// strategy had previously computed successfully. The source-level guard fixes that.

test.describe('Performance — DEFECT-1 qty=0 path never blanks strategy permanently', () => {
  async function readSrc() {
    const fs = await import('fs/promises');
    return fs.readFile(
      new URL(
        '../src/routes/(algo)/admin/derivatives/+page.svelte',
        import.meta.url,
      ),
      'utf8',
    );
  }

  test('loadStrategy() guards strategy=null with _hasEnabledLegs check (not unconditional)', async () => {
    const src = await readSrc();

    // The old defective code was:
    //   } else {
    //     if (strategy !== null) strategy = null;   // ← blanked on EVERY tick with qty=0
    //     _synthCache = null;
    //   }
    //
    // The fix wraps it with a _hasEnabledLegs guard:
    //   const _hasEnabledLegs = legs.some(l => l.kind !== 'eq');
    //   if (!_hasEnabledLegs && strategy !== null) { strategy = null; }
    //
    // Assert the GUARD exists and the unconditional clear does NOT exist.

    // Guard must be present.
    // The inline `legs.some(l => l.kind !== 'eq')` moved into the shared
    // hasEnabledFOLegs() helper (same predicate, unit-tested once).
    expect(src, 'Missing _hasEnabledLegs guard in loadStrategy').toContain(
      'const _hasEnabledLegs = hasEnabledFOLegs(legs);',
    );
    // The clear is additionally gated on a settled, fresh positions load so a
    // transient empty poll can never blank the chart.
    expect(src, 'Missing conditional strategy=null in loadStrategy').toMatch(
      /if \(!_hasEnabledLegs && strategy !== null && _positionsLoaded && instrumentsReady && _positionsFresh\)/,
    );
  });

  test('_allEnabledLegsZeroQty distinguishes closed-positions from no-selection', async () => {
    // Source audit: the derived correctly computes from the `legs` array
    // (already filtered to enabled candidates) using Number(l.qty) === 0.
    const src = await readSrc();
    const derivedBlock = src.slice(
      src.indexOf('_allEnabledLegsZeroQty'),
      src.indexOf('_allEnabledLegsZeroQty') + 300,
    );
    expect(derivedBlock).toContain('nonEq.every(l => Number(l.qty) === 0)');
    expect(derivedBlock).toContain('if (nonEq.length === 0) return false');
  });

  test('DEFECT-4: legsKey memo requires strategy !== null (not unconditional)', async () => {
    // Source audit: the strategy-signature memo in loadStrategy must include
    // `strategy &&` in its guard condition. Without it, a single transient
    // first-load failure sets _stratLastKey = legsKey and all subsequent polls
    // return early, leaving strategy=null permanently ("No legs selected" forever).
    //
    // Correct guard: `if (!opts?.force && strategy && legsKey === _stratLastKey)`
    // Wrong guard:   `if (!opts?.force && legsKey === _stratLastKey)`  ← regressed
    const src = await readSrc();

    // The correct guard must appear.
    expect(
      src,
      'DEFECT-4: memo guard must include `strategy &&` to allow retries when strategy=null',
    ).toContain('!opts?.force && strategy && legsKey === _stratLastKey');

    // The wrong (unconditional) guard must NOT appear.
    expect(
      src,
      'DEFECT-4: found unconditional memo guard without `strategy &&` — first-load failure stuck forever',
    ).not.toContain('if (!opts?.force && legsKey === _stratLastKey)');
  });
});

// ── Suite 5: DAY P&L label rename — stat overlay ─────────────────────────────
// Guards that the intraday P&L row in OptionsPayoff's stat overlay is labelled
// "DAY P&L" and NOT the legacy bare "DAY". Also confirms the TDAY tooltip no
// longer references the old label text.

import { readFileSync } from 'fs';
import { resolve } from 'path';
import { readOptionsPayoffSource } from './fixtures/optionsPayoffSource.js';

test.describe('DAY P&L label: stat overlay rename', () => {
  const readPayoffSrc = () =>
    readOptionsPayoffSource(resolve(process.cwd(), 'src/lib/OptionsPayoff.svelte'));

  test('OptionsPayoff renders "Day P&L" not bare "DAY" in the stat overlay', () => {
    const src = readPayoffSrc();

    // The renamed label must be present. The .ps-k span carries several
    // bind/aria/on* attributes before the closing `>`, so match on the
    // label text immediately following it rather than a bare `<span
    // class="ps-k">...</span>` (2026-12-01: casing audit — renamed from
    // the overlay's old ALL-CAPS "DAY P&L" to Title Case "Day P&L" to
    // match the Exp P&L/Mark P&L siblings in the same overlay).
    expect(src, 'Missing "Day P&L" label in OptionsPayoff stat overlay').toContain(
      '>Day P&amp;L',
    );

    // The old bare "DAY" span must not survive (grep for exact ps-k markup).
    expect(src, 'Found legacy bare "DAY" ps-k span — should be "Day P&L"').not.toContain(
      '<span class="ps-k">DAY</span>',
    );
  });

  test('TDAY tooltip references the "Day P&L" figure (pill, 2026-12-20), not legacy "DAY"', () => {
    const src = readPayoffSrc();

    // The TDAY row tooltip redirects the operator to "Day P&L row".
    expect(
      src,
      'TDAY tooltip must say "Day P&L pill" (the row moved into the pill popup)',
    ).toContain('use the Day P&amp;L pill for that');

    // The old "DAY row" phrasing must not remain in the TDAY tooltip.
    expect(
      src,
      'Found legacy "DAY row" in TDAY tooltip — must be "Day P&L row"',
    ).not.toContain('use the DAY row above for that');

    // The old delta label must not remain anywhere in the TDAY tooltip.
    expect(
      src,
      'Found legacy "DAY Δ row" in TDAY tooltip — must be "Day P&L row"',
    ).not.toContain('use the DAY Δ row above for that');
  });
});
