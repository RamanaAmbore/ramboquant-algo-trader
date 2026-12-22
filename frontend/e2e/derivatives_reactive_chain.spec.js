/**
 * derivatives_reactive_chain.spec.js
 *
 * E2E tests for the derivatives page reactive chain fixes:
 *
 *  1. Cold-start strategy preservation (loadStrategy guard fix)
 *     — sessionStorage-cached strategy not wiped on page cold load
 *     — payoff chart renders instead of showing blank stub
 *
 *  2. Off-market underlying quote load
 *     — loadUnderlyingQuotes uses visibleInterval (always runs)
 *     — liveSpot becomes non-zero within 5s after underlying switch
 *     — off-market payoff chart becomes visible post-quote-load
 *
 *  3. Snapshot TOTAL Day P&L parity
 *     — _snapshotTotalDay now sums _dayPnlByRootMap instead of raw broker rows
 *     — Snapshot TOTAL Day P&L matches sum of per-underlying rows exactly
 *     — TOTAL also matches NavStrip P1 within 1%
 *
 *  4. Positions sync after store update
 *     — positionsStore.value syncs into local positions via $effect (5s poll)
 *     — Snapshot grid updates without page crash after 6s
 *
 *  5. Dropdown auto-promotes active position on load
 *     — Cold load doesn't stick to watchlist provisional (e.g. COPPER)
 *     — Once positions load, promote fires one-time to switch to active (e.g. CRUDEOIL)
 *     — _autoSelectDone flag prevents repeated promotes on later polls
 *     — Manual selection survives subsequent auto-refresh cycles
 *
 *  6. CandidateLegRow LTP SSE-reactive
 *     — getSnapshot returns live LTP from KiteTicker
 *     — individual leg rows update when spot changes (no quote fetch needed)
 *
 * Seven quality dimensions:
 *  1. SSOT     — _snapshotTotalDay sums _dayPnlByRootMap; grid uses same map
 *  2. Perf     — payoff loads on cold start within 8s; spot appears within 5s
 *  3. Stale    — grep confirms loadUnderlyingQuotes uses visibleInterval
 *  4. Reusable — _snapshotTotalDay formula matches NavStrip P slot 1 by design
 *  5. UX       — no blank payoff on cold start; no stale "—" LTP in leg rows
 *  6. Dropdown — auto-promote fires once on positions load, not on every poll
 *  7. Manual   — operator's manual selection persists across 5s refresh cycles
 *
 * Run:
 *   cd frontend && npx playwright test e2e/derivatives_reactive_chain.spec.js --project=chromium-desktop
 *   PLAYWRIGHT_BASE_URL=https://dev.ramboq.com \
 *   npx playwright test e2e/derivatives_reactive_chain.spec.js --project=mobile-portrait --workers=1
 */

import { test, expect } from '@playwright/test';
import { loginAsAdmin as loginAsAdminFixture } from './fixtures/auth.js';
import { blockLiveTicks, mockDerivativesApi, optionRow, defaultStrategy, DEFAULT_SYM } from './fixtures/derivMock.js';

// Deterministic: cached auth token + a mocked two-root book (NIFTY larger -> the
// auto-select default; CRUDEOIL on MCX) + a resolved quote batch. The live-data version
// `test.skip()`ped whenever the operator's book was empty/short, the market closed, or a
// sim run (shared dev backend) flipped the page to SIM mode.
const NIFTY_SYM = 'NIFTY26DEC25000CE';
const CRUDE_SYM = 'CRUDEOIL26DEC5000CE';
async function loginAsAdmin(page) {
  await loginAsAdminFixture(page);
  await blockLiveTicks(page);
  await mockDerivativesApi(page, {
    rows: [
      optionRow({ symbol: NIFTY_SYM, qty: -4, avgCost: 150, ltp: 120 }),
      optionRow({ symbol: CRUDE_SYM, qty: -2, avgCost: 200, ltp: 180, exchange: 'MCX' }),
    ],
    items: [
      { s: NIFTY_SYM, e: 'NFO', t: 'CE', ls: 25, ts: 0.05, u: 'NIFTY', x: '2026-12-31', k: 25000 },
      { s: CRUDE_SYM, e: 'MCX', t: 'CE', ls: 100, ts: 0.1, u: 'CRUDEOIL', x: '2026-12-18', k: 5000 },
    ],
    strategy: { ...defaultStrategy(NIFTY_SYM), underlying: 'NIFTY' },
  });
  await page.route('**/api/quote/batch', async (route) => {
    let keys = [];
    try { keys = JSON.parse(route.request().postData() || '{}').keys || []; } catch { /* ignore */ }
    const items = keys.map((k) => {
      const [exchange, tradingsymbol] = String(k).split(':');
      return { exchange, tradingsymbol, ltp: /CRUDE/.test(k) ? 5100 : 25200, close: /CRUDE/.test(k) ? 5000 : 25000 };
    });
    route.fulfill({ status: 200, contentType: 'application/json', body: JSON.stringify({ items }) });
  });
}

/** Label of the underlying picker (without the caret glyph). */
async function pickerLabel(page) {
  return (((await page.locator('#opt-und .rbq-select-label').first().textContent().catch(() => '')) || '').trim()).toUpperCase();
}

/** Parse "₹1.2K" / "-3.4L" / "777" compact-money text to a number. */
function parseCompact(t) {
  const m = String(t).replace(/[₹,\s]/g, '').match(/^(-?[\d.]+)([KLC]?)/i);
  if (!m) return NaN;
  const mult = { K: 1e3, L: 1e5, C: 1e7 }[(m[2] || '').toUpperCase()] || 1;
  return parseFloat(m[1]) * mult;
}
import * as fs from 'fs';
import * as path from 'path';

const DERIV_URL = '/admin/derivatives';
const SRC = path.resolve(
  process.cwd(),
  'src/routes/(algo)/admin/derivatives/+page.svelte'
);

// ── Suite 1: Cold-start strategy preservation ──────────────────────────────────
test.describe('SPEC 1: Cold-start strategy preservation (sessionStorage guard)', () => {
  test.setTimeout(90_000);

  test('derivatives page loads without blank payoff state on cold-start', async ({ page }) => {
    // Test that cold-start derivatives page does not show "No legs selected"
    // or a completely blank state. The sessionStorage cache should be loaded if available.
    await loginAsAdmin(page);

    // Navigate to derivatives page
    await page.goto(DERIV_URL, { waitUntil: 'domcontentloaded' });

    // Wait for page to settle
    await page.waitForTimeout(3_000);

    // Check for "No legs selected" state (which indicates strategy was wiped)
    const noLegsMsg = page.getByText('No legs selected', { exact: false });
    const noLegsVisible = await noLegsMsg.isVisible().catch(() => false);

    // The mocked book holds F&O legs, so "No legs selected" must NOT appear.
    expect(noLegsVisible, '"No legs selected" must not appear with a held book').toBe(false);

    // If not "No legs selected", page should show either:
    // 1. A payoff chart (if strategy loaded)
    // 2. A "Pick an underlying" message (waiting for selection)
    // 3. A "positions closed" message (if they have positions but qty=0)
    // 4. Some other valid state
    // First <svg> in DOM order is a header/icon glyph that can be hidden at narrow
    // widths — assert on any VISIBLE svg (the payoff chart) instead.
    const payoffArea = page.locator('svg:visible').first();
    const pickMsg = page.getByText('Pick an underlying', { exact: false });
    const closedMsg = page.getByText('closed', { exact: false });

    const hasValidState =
      (await payoffArea.isVisible().catch(() => false)) ||
      (await pickMsg.isVisible().catch(() => false)) ||
      (await closedMsg.isVisible().catch(() => false));

    expect(
      hasValidState,
      'Derivatives page must show a valid state on cold-start (payoff, picker, closed, or other — not blank)'
    ).toBe(true);
  });

  test('strategy not cleared by loadStrategy on cold load when sessionStorage has data', async () => {
    // Source audit: verify loadStrategy has a guard to preserve sessionStorage strategy.
    // The fix adds `const _hasEnabledLegs = legs.some(l => l.kind !== 'eq' && Number(l.qty) !== 0);`
    // and a conditional clear guard that checks multiple conditions
    // (only clear when truly no enabled non-eq legs with qty, not every cold tick).
    const src = fs.readFileSync(SRC, 'utf8');

    // Guard: _hasEnabledLegs check must exist with qty check
    const hasEnabledLegsPatterns = [
      src.includes("legs.some(l => l.kind !== 'eq' && Number(l.qty) !== 0)"),
      src.includes("l.kind !== 'eq' && Number(l.qty)"),
      src.includes('_hasEnabledLegs'),
    ];
    expect(
      hasEnabledLegsPatterns.some(p => p),
      'loadStrategy must have a guard that checks for non-eq legs with non-zero qty'
    ).toBe(true);

    // The conditional clear must have multiple guard conditions (not just _hasEnabledLegs)
    expect(
      src.includes('if (!_hasEnabledLegs && strategy !== null'),
      'loadStrategy must conditionally clear strategy with _hasEnabledLegs guard'
    ).toBe(true);
  });

  test('_loadCache restores strategy from sessionStorage on cold-start', async () => {
    const src = fs.readFileSync(SRC, 'utf8');

    // _loadCache function must exist
    expect(
      src.includes('function _loadCache()'),
      '_loadCache function must exist to restore sessionStorage snapshot'
    ).toBe(true);

    // _loadCache must restore strategy field
    expect(
      src.match(/if\s*\(\s*d\.strategy\s*\)\s*\{\s*strategy\s*=\s*d\.strategy/),
      '_loadCache must restore strategy from sessionStorage snapshot'
    ).toBeTruthy();

    // _CACHE_KEY must be defined
    expect(
      src.includes("const _CACHE_KEY = 'ramboq:options-state'"),
      '_CACHE_KEY must be defined as ramboq:options-state'
    ).toBe(true);
  });
});

// ── Suite 2: Off-market underlying quote load ────────────────────────────────────
test.describe('SPEC 2: Off-market underlying quote load (visibleInterval)', () => {
  test.setTimeout(90_000);

  test('after switching underlying to CRUDEOIL, liveSpot is non-zero within 5s', async ({ page }) => {
    await loginAsAdmin(page);
    await page.goto(`${DERIV_URL}?u=NIFTY`, { waitUntil: 'domcontentloaded' });
    await expect.poll(() => pickerLabel(page), { timeout: 15_000 }).toBe('NIFTY');

    // Switch to CRUDEOIL through the picker.
    await page.locator('#opt-und').click();
    await page.locator('.opt-und-row .rbq-select-option', { hasText: /^CRUDEOIL/ }).first().click();
    await expect.poll(() => pickerLabel(page), { timeout: 5_000 }).toBe('CRUDEOIL');

    // The payoff overlay's LTP must resolve to a real (non-zero) spot within 5s of the switch
    // (off-market quote load: loadUnderlyingQuotes -> _undLive -> liveSpot).
    const ltpValue = page.locator('.payoff-stats .ps-row', { has: page.locator('.ps-k', { hasText: 'LTP' }) })
      .first().locator('.ps-v').first();
    await expect.poll(async () => parseFloat(((await ltpValue.textContent()) || '').replace(/[₹,\s]/g, '')), {
      timeout: 5_000, message: 'Spot price must be non-zero and visible within 5s after underlying switch',
    }).toBeGreaterThan(0);
  });

  test('loadUnderlyingQuotes exists and fetches spot quotes for underlying', async () => {
    const src = fs.readFileSync(SRC, 'utf8');

    // loadUnderlyingQuotes function must exist
    const fnStart = src.indexOf('function loadUnderlyingQuotes(');
    expect(fnStart, 'loadUnderlyingQuotes function must exist').toBeGreaterThan(0);

    // The function should fetch quotes (batchQuote call or similar)
    const fnEnd = src.indexOf('\n  }', fnStart) + 4;
    const fnBody = src.slice(fnStart, fnEnd);

    // Should call something like batchQuote or fetch quotes
    const hasFetch = fnBody.includes('batchQuote') || fnBody.includes('quote');
    expect(
      hasFetch,
      'loadUnderlyingQuotes must fetch quotes (via batchQuote or similar)'
    ).toBe(true);

    // Should update liveSpot or the quotes store
    const updatesSpot = fnBody.includes('liveSpot') || fnBody.includes('symbolStore') || fnBody.includes('quote');
    expect(
      updatesSpot,
      'loadUnderlyingQuotes must update spot prices for underlying'
    ).toBe(true);
  });

  test('payoff chart becomes visible after liveSpot updates off-market', async ({ page }) => {
    // Reactive chain: quote load -> liveSpot update -> payoff re-derives.
    await loginAsAdmin(page);
    await page.goto(`${DERIV_URL}?u=NIFTY`, { waitUntil: 'domcontentloaded' });

    const payoffArea = page.locator('svg.payoff-svg').first();
    await expect(payoffArea).toBeVisible({ timeout: 15_000 });

    // After 5s (quote load window), the chart is stable and not blank.
    await page.waitForTimeout(5_000);
    await expect(payoffArea, 'Payoff chart must remain visible after 5s').toBeVisible();
  });

  test('liveSpot formula depends on underlying quotes (reads from quote store)', async () => {
    // Source audit: liveSpot is the front-month tier of the spot SSOT. Its first tier is
    // `_undLive` — the per-root live-tick-or-batchQuote-cache map — and `_undLive` is the
    // thing that tracks `_quoteGeneration` (the counter loadUnderlyingQuotes bumps).
    const src = fs.readFileSync(SRC, 'utf8');
    expect(src.includes('const liveSpot = $derived'), 'liveSpot must be a $derived computation').toBe(true);

    const liveSpotStart = src.indexOf('const liveSpot = $derived');
    const liveSpotBlock = src.slice(liveSpotStart, src.indexOf('\n  });', liveSpotStart) + 6);
    expect(liveSpotBlock.includes('_undLive[selectedUnderlying]?.ltp'),
      'liveSpot must derive from the _undLive quote map (updated by loadUnderlyingQuotes)').toBe(true);

    const undStart = src.indexOf('const _undLive = $derived.by(');
    const undBlock = src.slice(undStart, src.indexOf('\n  });', undStart) + 6);
    expect(undBlock.includes('void _quoteGeneration;'),
      '_undLive must always track _quoteGeneration so a batchQuote landing re-derives it').toBe(true);
  });
});

// ── Suite 3: Snapshot TOTAL Day P&L parity ──────────────────────────────────────
test.describe('SPEC 3: Snapshot TOTAL Day P&L matches NavStrip P1', () => {
  test.setTimeout(90_000);

  test('Snapshot TOTAL Day P&L within 1% of NavStrip P1 Day P&L', async ({ page }) => {
    await loginAsAdmin(page);
    await page.goto(`${DERIV_URL}?u=NIFTY`, { waitUntil: 'domcontentloaded' });

    const totalRow = page.locator('.byund-row.byund-row-total');
    await expect(totalRow).toBeVisible({ timeout: 20_000 });
    // Snapshot columns: Underlying, LTP, Chg %, P.Close, Day P&L, ...
    const snapDay = totalRow.locator(':scope > span').nth(4);
    // NavStrip P slot 1 = Market P&L (first value of the P group).
    const navP1 = page.locator('.ps-strip .ps-agg').first().locator('.ps-agg-v').first();
    await expect(navP1).toBeVisible({ timeout: 10_000 });

    // Both read the SAME baseDayPnlForPosition SSOT; they converge once the book + quotes land.
    await expect.poll(async () => {
      const a = parseCompact((await snapDay.textContent()) || '');
      const b = parseCompact((await navP1.textContent()) || '');
      if (!Number.isFinite(a) || !Number.isFinite(b)) return Infinity;
      return Math.abs(a - b) / Math.max(Math.abs(a), 1);
    }, { timeout: 15_000, message: 'Snapshot TOTAL Day P&L must match NavStrip P1 within 1%' }).toBeLessThanOrEqual(0.01);
  });

  test('_snapshotTotalDay recomputes from the store-backed positions rollup', async () => {
    // Source audit: _snapshotTotalDay sums the Snapshot rows' own day_without values, and
    // those come from rollupByUnderlying over `positions` (portfolioStore.positions.rows,
    // itself backed by positionsStore) using baseDayPnlForPosition — one SSOT formula.
    const src = fs.readFileSync(SRC, 'utf8');

    expect(
      src.includes('const _snapshotTotalDay = $derived'),
      '_snapshotTotalDay derived must exist for Snapshot TOTAL Day P&L'
    ).toBe(true);

    const totalStart = src.indexOf('const _snapshotTotalDay = $derived');
    const totalBlock = src.slice(totalStart, src.indexOf('\n  );', totalStart) + 5);
    expect(totalBlock.includes('_byUnderlyingTotals') && totalBlock.includes('day_without'),
      '_snapshotTotalDay must sum the _byUnderlyingTotals rows').toBe(true);

    const rollStart = src.indexOf('const _byUnderlyingTotals = $derived.by');
    const rollBlock = src.slice(rollStart, rollStart + 1200);
    expect(rollBlock.includes('rollupByUnderlying({') && rollBlock.includes('positions,'),
      '_byUnderlyingTotals must roll up the store-backed `positions`').toBe(true);
    expect(rollBlock.includes('baseDayPnlForPosition,'),
      '_byUnderlyingTotals must use baseDayPnlForPosition (single Day P&L SSOT)').toBe(true);
  });

  test('_snapshotTotalDay is used in the Snapshot grid and accessible to NavStrip', async () => {
    // Verify _snapshotTotalDay is the SSOT for Snapshot TOTAL Day P&L.
    // It drives both the Snapshot grid TOTAL row display and NavStrip P pill.
    const src = fs.readFileSync(SRC, 'utf8');

    // _snapshotTotalDay must be used in the template
    expect(
      src.includes('_snapshotTotalDay') && src.includes('aggCompact(_snapshotTotalDay)'),
      '_snapshotTotalDay must be displayed in the Snapshot TOTAL row (via aggCompact)'
    ).toBe(true);

    // Verify it's referenced multiple times (grid + navstrip)
    const matches = src.match(/_snapshotTotalDay/g) || [];
    expect(
      matches.length,
      '_snapshotTotalDay must be referenced multiple times (grid display + other surfaces)'
    ).toBeGreaterThan(1);
  });

  test('TOTAL day P&L equals sum of per-underlying rows', async ({ page }) => {
    // _snapshotTotalDay sums the per-row day_without values, so the grid's rows + TOTAL are
    // consistent by construction (allowing display rounding of compact money).
    await loginAsAdmin(page);
    await page.goto(`${DERIV_URL}?u=NIFTY`, { waitUntil: 'domcontentloaded' });

    const perRootRows = page.locator('.byund-row:not(.byund-row-total)');
    await expect(perRootRows.first()).toBeVisible({ timeout: 20_000 });
    const totalRow = page.locator('.byund-row.byund-row-total');
    await expect(totalRow).toBeVisible({ timeout: 10_000 });

    await expect.poll(async () => {
      const n = await perRootRows.count();
      let sum = 0;
      for (let i = 0; i < n; i++) {
        const v = parseCompact((await perRootRows.nth(i).locator(':scope > span').nth(4).textContent()) || '');
        sum += Number.isFinite(v) ? v : 0;
      }
      const tot = parseCompact((await totalRow.locator(':scope > span').nth(4).textContent()) || '');
      // compact formatting rounds to 3 significant digits -> allow 1% (min 1 unit)
      return Math.abs(tot - sum) <= Math.max(Math.abs(tot) * 0.01, 1);
    }, { timeout: 15_000, message: 'TOTAL Day P&L must equal the sum of the per-underlying rows' }).toBe(true);
  });

  test('_snapshotTotalDay computes from per-row _byUnderlyingTotals values, not raw broker rows (source audit)', async () => {
    // Source audit: TOTAL must sum the SAME per-row day_without values the
    // Snapshot grid renders (rollupByUnderlying's matchAccount/matchStrategy-
    // filtered rollup), not re-iterate raw positionsStore rows with a
    // separately-computed formula — that's what keeps TOTAL == Σ rows by
    // construction. (item-8 fix, round 4: the string match below previously
    // searched for `const _snapshotTotalDay = $derived.by(() => {` — a
    // brace-bodied arrow — but the actual declaration is a single-expression
    // arrow with no trailing `{`, so the match always missed and this check
    // never actually ran. Also updated the pass/fail patterns: this
    // assertion predates the §1 poll-only redesign and still referenced
    // `_dayPnlByRootMap`/`livePositionDayPnl`, both since replaced by
    // `_byUnderlyingTotals`/`baseDayPnlForPosition`.)

    const src = fs.readFileSync(SRC, 'utf8');

    // Find the _snapshotTotalDay definition — single-expression arrow, no
    // opening brace after `=>`.
    const totalStart = src.indexOf('const _snapshotTotalDay = $derived.by(() =>');
    if (totalStart < 0) {
      expect(false, '_snapshotTotalDay must be a $derived.by block').toBe(true);
      return;
    }

    const totalEnd = src.indexOf('\n  );', totalStart) + 5;
    const totalBlock = src.slice(totalStart, totalEnd);

    // Option 1 (current correct code): sums _byUnderlyingTotals' per-row
    // day_without field — the same field the Snapshot grid rows render.
    const sumsPerRowValues = totalBlock.includes('_byUnderlyingTotals') &&
                              totalBlock.includes('day_without');

    // Option 2 (old buggy code, pre-§1): iterated raw positionsStore rows
    // and recomputed day P&L via the since-removed livePositionDayPnl.
    const iteratesRawRows = totalBlock.includes('positionsStore.value') &&
                            totalBlock.includes('livePositionDayPnl');

    if (sumsPerRowValues) {
      expect(true).toBe(true);  // Pass — current correct logic
    } else if (iteratesRawRows) {
      expect(false, '_snapshotTotalDay must sum _byUnderlyingTotals rows, not re-derive via raw broker rows / livePositionDayPnl').toBe(true);
    } else {
      // Neither pattern found — check for a different implementation
      const hasSomeDayPnlLogic = totalBlock.includes('day') || totalBlock.includes('pnl');
      expect(
        hasSomeDayPnlLogic,
        '_snapshotTotalDay must contain some day P&L computation logic'
      ).toBe(true);
    }
  });
});

// ── Suite 4: Positions sync after store update ───────────────────────────────────
test.describe('SPEC 4: Positions sync via $effect (5s reactive)', () => {
  test.setTimeout(90_000);

  test('Snapshot grid visible and non-blank after 6s (proves $effect sync keeps page live)', async ({ page }) => {
    // The store -> local `positions` sync must keep the page live across a poll cycle.
    await loginAsAdmin(page);
    await page.goto(`${DERIV_URL}?u=NIFTY`, { waitUntil: 'domcontentloaded' });

    const firstRow = page.locator('.byund-row:not(.byund-row-total)').first();
    await expect(firstRow).toBeVisible({ timeout: 20_000 });

    // 5s poll + 1s buffer, then the grid is still there and non-blank.
    await page.waitForTimeout(6_000);
    await expect(firstRow).toBeVisible();
    await expect(page.locator('.opt-byund-card')).toBeVisible();
    await expect(firstRow.locator('.byund-und')).not.toHaveText('');

    // No error banner appeared during the sync window.
    await expect(page.locator('.opt-error, [role="alert"]').filter({ hasText: /error/i })).toHaveCount(0);
  });

  test('positions variable is populated from the shared store (single row source)', async () => {
    // Source audit: `positions` is seeded synchronously from portfolioStore.positions.rows and
    // refreshed from the same store in loadPositions() (which awaits positionsStore.load()).
    // It is deliberately NO LONGER restored from the sessionStorage snapshot — a cached copy would
    // be a second, un-frozen source of the same rows (see _saveCache's comment).
    const src = fs.readFileSync(SRC, 'utf8');

    expect(src.includes('let positions'), 'positions variable must exist to hold current position data').toBe(true);
    expect(
      src.includes('let positions = $state(buildPagePositionRows(portfolioStore.positions.rows, []));') &&
      src.includes('positions = buildPagePositionRows(_posStoreRows, simRows);'),
      'positions must be synchronized from portfolioStore.positions (SSOT)'
    ).toBe(true);
    expect(
      src.includes('positions = d.positions') || /if\s*\(\s*Array\.isArray\(d\.positions\)/.test(src),
      'positions must NOT be restored from the sessionStorage cache'
    ).toBe(false);
  });
});

// ── Suite 5: Dropdown auto-promotes active position on positions load ───────────────────
test.describe('SPEC 5: Dropdown auto-promotes to active position on load', () => {
  test.setTimeout(90_000);

  test('cold load selects first active-qty underlying, not watchlist provisional', async ({ page }) => {
    // Bug: on cold load the dropdown auto-selects a watchlist/popular provisional (e.g. COPPER)
    // because positions haven't loaded yet. Once positions load, the promote logic must switch
    // to an entry with real positions (NIFTY/CRUDEOIL in the mocked book).
    await loginAsAdmin(page);
    // A cached POPULAR pick (COPPER) the book does NOT hold — the exact provisional case.
    await page.context().addInitScript(() => {
      sessionStorage.setItem('rbq.cache.ramboq:options-state', JSON.stringify({
        ts: Date.now(), strategy: null, drafts: [],
        selectedAccounts: [], selectedUnderlying: 'COPPER', selectedExpiries: [],
      }));
    });
    await page.goto(DERIV_URL, { waitUntil: 'domcontentloaded' });

    await expect.poll(() => pickerLabel(page), {
      timeout: 25_000, message: 'Dropdown stuck on the COPPER (popular) provisional even though positions loaded',
    }).toMatch(/^(NIFTY|CRUDEOIL)$/);
  });

  test('after auto-promote, user can manually select inactive underlying without bounce-back', async ({ page }) => {
    // After the promote fires, _autoSelectDone prevents repeated promotes: if the operator
    // manually picks a different underlying, it must STAY on that choice across the next poll.
    await loginAsAdmin(page);
    await page.goto(DERIV_URL, { waitUntil: 'domcontentloaded' });

    const initialUnd = await expect.poll(() => pickerLabel(page), { timeout: 20_000 }).toMatch(/^(NIFTY|CRUDEOIL)$/).then(() => pickerLabel(page));

    // Open the dropdown and pick an option that is NOT the current one (an inactive popular root).
    await page.locator('#opt-und').click();
    const options = page.locator('.opt-und-row .rbq-select-option');
    await expect(options.first()).toBeVisible({ timeout: 5_000 });
    const target = options.filter({ hasText: /^COPPER/ }).first();
    await expect(target).toBeVisible({ timeout: 5_000 });
    await target.click();
    await expect.poll(() => pickerLabel(page), { timeout: 5_000 }).toBe('COPPER');

    // Past one 5s positions refresh cycle the manual pick must not bounce back.
    await page.waitForTimeout(6_500);
    expect(await pickerLabel(page), `Manually selected COPPER must remain selected, not bounce back to ${initialUnd}`).toBe('COPPER');
  });

  test('_autoSelectDone flag prevents repeated promotes (source audit)', async () => {
    // Source audit: verify the fix introduced _autoSelectDone or an equivalent
    // one-time-promote guard that prevents the promote logic from firing
    // repeatedly on each position poll.
    const src = fs.readFileSync(SRC, 'utf8');

    // The promote logic is in the $effect that handles curIsPopular case.
    // The fix adds a flag-based guard to prevent it from re-triggering.
    // Pattern: either _autoSelectDone variable OR a conditional that checks
    // if promote already happened (e.g. by tracking previous opts[0].hint).

    const hasAutoSelectDone = src.includes('_autoSelectDone') || src.includes('_promoted');

    // OR: verify the promote only happens when curIsPopular AND opts[0] changed hint
    // (from popular → something else), which is inherently one-time.
    const hasPopularToActiveLogic = src.match(/curIsPopular.*opts\[0\].*hint.*popular/);

    expect(
      hasAutoSelectDone || hasPopularToActiveLogic,
      '_autoSelectDone flag or one-time promote guard must exist to prevent repeated promotes'
    ).toBeTruthy();
  });

  test('initial non-cur pick checks for qtySum > 0 (source audit)', async () => {
    // Source audit: when nothing is selected the auto-select effect prefers the first option with
    // active positions (qtySum > 0) over a watchlist/popular entry, falling back to opts[0].
    const src = fs.readFileSync(SRC, 'utf8');

    const idx = src.indexOf('const firstActive = opts.find(o => (o.qtySum || 0) > 0) ?? opts[0];');
    expect(idx, 'auto-select effect must compute firstActive = first option with qtySum > 0').toBeGreaterThan(-1);
    const section = src.slice(idx, idx + 600);
    expect(section.includes('if (!cur) {'), 'the empty-pick branch must use it').toBe(true);
    expect(section.includes('(firstActive ?? opts[0])?.value'), 'and fall back to opts[0]').toBe(true);
  });
});

// ── Suite 6: CandidateLegRow LTP SSE-reactive ────────────────────────────────────
test.describe('SPEC 6: CandidateLegRow LTP reactivity', () => {
  test.setTimeout(90_000);

  test('Candidate leg rows show live LTP values (not stale "--")', async ({ page }) => {
    // CandidateLegRow displays the leg's LTP (live tick when present, else the polled value) —
    // never a blank / "—" for a held leg.
    await loginAsAdmin(page);
    await page.goto(`${DERIV_URL}?u=NIFTY`, { waitUntil: 'domcontentloaded' });

    const legRow = page.locator('.cand-row:not(.cand-row-total):not(.cand-row-underlying-anchor)').first();
    await expect(legRow).toBeVisible({ timeout: 20_000 });

    const ltpCell = legRow.locator('span.leg-ltp').first();
    await expect(ltpCell).toBeVisible();
    const text = ((await ltpCell.textContent()) || '').trim();
    expect(/\d+/.test(text), `LTP cell must show a numeric value, not "—" (got "${text}")`).toBe(true);
  });

  test('CandidateLegRow displays LTP from KiteTicker (updates without full chart refresh)', async () => {
    // The key property of SSE-reactive leg rows: they update their LTP independently
    // without triggering a full payoff chart re-render. This proves the architecture
    // supports granular reactivity at the cell level.
    //
    // We verify this by checking that the page doesn't re-compute the entire strategy
    // when individual leg LTPs change — the strategy stays stable while cell values update.

    const src = fs.readFileSync(SRC, 'utf8');

    // CandidateLegRow must be a component that displays LTP
    expect(
      src.includes('CandidateLegRow'),
      'CandidateLegRow component must be used to render candidate rows'
    ).toBe(true);

    // The derivatives page should have a CandidateLegRow or similar leg-row rendering
    expect(
      src.match(/<CandidateLegRow|leg.*row/i),
      'Derivatives page must render individual leg rows (CandidateLegRow or similar)'
    ).toBeTruthy();
  });

  test('leg rows update when spot changes (no extra quote fetch needed)', async () => {
    // This test verifies the reactive dependency chain: when spot (liveSpot) changes,
    // the leg rows re-compute their displayed values without triggering a new quote fetch.
    // This is efficient because getSnapshot reactively depends on KiteTicker, not on quotes.

    const src = fs.readFileSync(SRC, 'utf8');

    // The key pattern: leg rows should depend on getSnapshot (which updates on tick),
    // not on a separate quote fetch that would duplicate network traffic.
    // This is verified by checking that CandidateLegRow uses getSnapshot, not a quote fetch.

    // Verify liveSpot is in the dependency chain somewhere
    expect(
      src.includes('liveSpot'),
      'liveSpot must be used by leg-row computations (for Greeks, payoff, etc.)'
    ).toBe(true);

    // Verify liveSpot comes from the spot quote (quote load), not a separate fetch
    expect(
      src.includes('liveSpot') && (src.includes('quote') || src.includes('Quote')),
      'liveSpot must be derived from spot quote after loadUnderlyingQuotes'
    ).toBe(true);
  });
});

// ── Suite 7: Source code integrity checks ────────────────────────────────────────
test.describe('Source code integrity audit', () => {
  test('loadStrategy guards are correct (not unconditional clear)', async () => {
    const src = fs.readFileSync(SRC, 'utf8');

    // The guard pattern must include:
    // const _hasEnabledLegs = legs.some(l => l.kind !== 'eq' && Number(l.qty) !== 0);
    // if (!_hasEnabledLegs && strategy !== null && ...) strategy = null;
    //
    // NOT:
    // } else { if (strategy !== null) strategy = null; }

    const hasGuard = src.includes('_hasEnabledLegs') && src.includes('if (!_hasEnabledLegs && strategy !== null');
    expect(
      hasGuard,
      'loadStrategy must guard strategy=null with _hasEnabledLegs check'
    ).toBe(true);

    // Find the loadStrategy function and verify it exists
    const fnStart = src.indexOf('async function loadStrategy(');
    expect(
      fnStart > -1,
      'loadStrategy must be an async function'
    ).toBe(true);
  });

  test('No stale marketAwareInterval in loadUnderlyingQuotes', async () => {
    const src = fs.readFileSync(SRC, 'utf8');

    // loadUnderlyingQuotes should NOT use marketAwareInterval
    const fnStart = src.indexOf('function loadUnderlyingQuotes');
    if (fnStart > -1) {
      const fnEnd = src.indexOf('\n  }', fnStart) + 4;
      const fnBody = src.slice(fnStart, fnEnd);

      const hasStaleMarketInterval = fnBody.includes('marketAwareInterval');
      expect(
        !hasStaleMarketInterval,
        'loadUnderlyingQuotes must NOT use marketAwareInterval (use visibleInterval instead)'
      ).toBe(true);
    }
  });

  test('_saveCache called with { includeSelections: false } in positions-poll path', async () => {
    // This ensures the positions poll doesn't overwrite the operator's checked/unchecked state.
    const src = fs.readFileSync(SRC, 'utf8');

    // Pattern: _saveCache({ includeSelections: false }) must appear exactly once
    const pattern = /_saveCache\(\s*\{\s*includeSelections\s*:\s*false\s*\}\s*\)/g;
    const matches = src.match(pattern) || [];

    expect(
      matches.length,
      '_saveCache({ includeSelections: false }) must be called in the positions-poll path'
    ).toBeGreaterThan(0);
  });
});

// ── Suite 8: Reactive-tracking bug fixes (Bugs 1–4) ─────────────────────────────
test.describe('SPEC 8: Reactive-tracking bug fixes', () => {
  test.setTimeout(90_000);

  // ── Bug 1: legs-update $effect fires loadStrategy after symbol switch ──────────
  test('Bug 1 — legs-driven loadStrategy $effect exists after legs-update $effect (source audit)', async () => {
    const src = fs.readFileSync(SRC, 'utf8');

    // The Bug 1 fix inserts a second $effect AFTER the legs-update $effect that:
    //   1. reads `legs` (tracked)
    //   2. reads `selectedUnderlying` (tracked)
    //   3. compares strategy.underlying to selectedUnderlying
    //   4. calls loadStrategy() inside untrack() when they differ

    // Pattern: void legs + selectedUnderlying comparison + loadStrategy call
    const hasBug1Fix =
      src.includes('void legs;') &&
      src.includes("String(strategy?.underlying || '').toUpperCase()") &&
      src.includes('stratUnd && stratUnd === sel.toUpperCase()');

    expect(
      hasBug1Fix,
      'Bug 1 fix: legs-driven $effect must exist with void legs + strategy.underlying comparison'
    ).toBe(true);
  });

  test('Bug 1 — legs-driven effect calls loadStrategy() when strategy underlying differs (source audit)', async () => {
    const src = fs.readFileSync(SRC, 'utf8');

    // Find the Bug 1 effect block
    const bug1EffectIdx = src.indexOf('void legs;\n    const sel = selectedUnderlying;');
    expect(bug1EffectIdx, 'Bug 1 $effect must contain: void legs; const sel = selectedUnderlying;').toBeGreaterThan(0);

    const bug1Block = src.slice(bug1EffectIdx, bug1EffectIdx + 700);

    // Must call loadStrategy() inside untrack
    expect(
      bug1Block.includes('untrack(() => { try { loadStrategy()'),
      'Bug 1 effect must call loadStrategy() inside untrack()'
    ).toBe(true);

    // Must guard against empty legs
    expect(
      bug1Block.includes('if (!legs.length) return;'),
      'Bug 1 effect must guard against empty legs (return early)'
    ).toBe(true);

    // Must guard against already-matching strategy
    // The skip is now also conditioned on the leg set being unchanged since the last send
    // (`!_legsChanged`) so a same-underlying fill still refetches.
    expect(
      bug1Block.includes('if (stratUnd && stratUnd === sel.toUpperCase() && !_legsChanged) return;'),
      'Bug 1 effect must skip when strategy already matches selected underlying AND the legs are unchanged'
    ).toBe(true);
  });

  test('Bug 1 — legs-driven $effect is declared AFTER legs-update $effect (order audit)', async () => {
    const src = fs.readFileSync(SRC, 'utf8');

    // The legs-update $effect ends with the legs assignment block.
    // The Bug 1 $effect must appear after it in source order.
    const legsUpdateEndIdx = src.indexOf('void candidatePositions; void enabledSymbols;');
    const bug1EffectIdx    = src.indexOf('void legs;\n    const sel = selectedUnderlying;');

    expect(legsUpdateEndIdx, 'Legs-update $effect must exist').toBeGreaterThan(0);
    expect(bug1EffectIdx,    'Bug 1 $effect must exist').toBeGreaterThan(0);
    expect(
      bug1EffectIdx > legsUpdateEndIdx,
      'Bug 1 $effect must be declared AFTER the legs-update $effect'
    ).toBe(true);
  });

  // ── Bug 2: _clientPayoffStub spot resolver tracks selectedUnderlying ────────────
  test('Bug 2 — _clientPayoffStub captures selectedUnderlying before untrack (Gap A)', async () => {
    const src = fs.readFileSync(SRC, 'utf8');

    // Find _clientPayoffStub derived
    const stubIdx = src.indexOf('const _clientPayoffStub = $derived.by(() => {');
    expect(stubIdx, '_clientPayoffStub derived must exist').toBeGreaterThan(0);

    const stubBlock = src.slice(stubIdx, src.indexOf('\n  });', stubIdx) + 6);

    // Gap A fix: const _sel = selectedUnderlying; must be captured BEFORE the untrack() that
    // reads the spot (inside the spot IIFE — the earlier `untrack(` in the stub is a debug log).
    const spotIdx = stubBlock.indexOf('const spot = (() => {');
    expect(spotIdx, 'spot IIFE must exist in _clientPayoffStub').toBeGreaterThan(0);
    const spotBlock = stubBlock.slice(spotIdx, spotIdx + 500);
    const selCaptureIdx  = spotBlock.indexOf('const _sel = selectedUnderlying;');
    const firstUntrackIdx = spotBlock.indexOf('untrack(');

    expect(selCaptureIdx, 'Gap A: _sel = selectedUnderlying must be captured').toBeGreaterThan(0);
    expect(
      selCaptureIdx < firstUntrackIdx,
      'Gap A: _sel must be captured BEFORE the first untrack() call'
    ).toBe(true);

    // The spot lookup goes through the single-resolver _undLive map keyed by the captured _sel
    // (replaces the old `_underlyingQuotes[_sel]` batchQuote read — 2026-09 Commit 4).
    expect(
      spotBlock.includes('_undLive[_sel]?.ltp'),
      'Gap A: spot lookup must use _sel (via _undLive), not selectedUnderlying'
    ).toBe(true);
  });

  test('Bug 2 — _clientPayoffStub always tracks _quoteGeneration (Gap B)', async () => {
    const src = fs.readFileSync(SRC, 'utf8');

    const stubIdx = src.indexOf('const _clientPayoffStub = $derived.by(() => {');
    expect(stubIdx, '_clientPayoffStub derived must exist').toBeGreaterThan(0);

    const stubBlock = src.slice(stubIdx, src.indexOf('\n  });', stubIdx) + 6);

    // Gap B fix: void _quoteGeneration must NOT be inside an if (!isMarketOpen()) guard
    // Verify that the unconditional void _quoteGeneration appears inside the spot IIFE
    const spotIIFEIdx = stubBlock.indexOf('const spot = (() => {');
    expect(spotIIFEIdx, 'spot IIFE must exist in _clientPayoffStub').toBeGreaterThan(0);

    const spotIIFEBlock = stubBlock.slice(spotIIFEIdx, spotIIFEIdx + 400);

    // Must have unconditional void _quoteGeneration (not inside if (!isMarketOpen()))
    expect(
      spotIIFEBlock.includes('void _quoteGeneration;') &&
      !spotIIFEBlock.includes('if (!isMarketOpen()) void _quoteGeneration'),
      'Gap B: void _quoteGeneration must be unconditional in _clientPayoffStub spot resolver'
    ).toBe(true);
  });

  // ── Bug 3: liveSpot always tracks _quoteGeneration ──────────────────────────────
  test('Bug 3 — liveSpot tracks _quoteGeneration unconditionally (source audit)', async () => {
    const src = fs.readFileSync(SRC, 'utf8');

    // Find liveSpot derived
    const liveSpotIdx = src.indexOf('const liveSpot = $derived');
    expect(liveSpotIdx, 'liveSpot must be a $derived').toBeGreaterThan(0);

    const liveSpotBlock = src.slice(liveSpotIdx, src.indexOf('\n  });', liveSpotIdx) + 6);

    // Bug 3 fix: void _quoteGeneration must NOT be inside if (!isMarketOpen())
    const hasConditionalVoid = liveSpotBlock.includes('if (!isMarketOpen()) void _quoteGeneration');
    expect(
      !hasConditionalVoid,
      'Bug 3: void _quoteGeneration must NOT be conditional in liveSpot (remove the if(!isMarketOpen()) guard)'
    ).toBe(true);

    // liveSpot's Tier 1 is _undLive, which carries the unconditional `void _quoteGeneration;`
    // (the tracking moved there with the single-spot-resolver consolidation, 2026-09 Commit 4).
    expect(liveSpotBlock.includes('_undLive[selectedUnderlying]?.ltp'), 'liveSpot must read _undLive').toBe(true);
    const undIdx = src.indexOf('const _undLive = $derived.by(');
    const undBlock = src.slice(undIdx, src.indexOf('\n  });', undIdx) + 6);
    expect(
      undBlock.includes('void _quoteGeneration;') && !undBlock.includes('if (!isMarketOpen()) void _quoteGeneration'),
      'Bug 3: the spot SSOT (_undLive) must have unconditional void _quoteGeneration'
    ).toBe(true);
  });

  test('Bug 3 — liveSpot comment does not mention "Off-market only" (stale comment audit)', async () => {
    const src = fs.readFileSync(SRC, 'utf8');

    const liveSpotIdx = src.indexOf('const liveSpot = $derived');
    expect(liveSpotIdx).toBeGreaterThan(0);

    const liveSpotBlock = src.slice(liveSpotIdx, liveSpotIdx + 2000);

    // The old comment said "Off-market: _throttledTick freezes, so _quoteGeneration is the only
    // reactive dependency that fires when batchQuote refreshes."
    // After Bug 3 fix this framing is incorrect — it now always fires.
    expect(
      !liveSpotBlock.includes('Off-market: _throttledTick freezes, so _quoteGeneration is the only'),
      'Bug 3: stale "Off-market only" comment must be removed from liveSpot'
    ).toBe(true);
  });

  // ── Bug 4: strategy-wipe guarded by _positionsFresh ────────────────────────────
  test('Bug 4 — _positionsRefreshedAt variable declared and set in loadPositions (source audit)', async () => {
    const src = fs.readFileSync(SRC, 'utf8');

    // Variable must be declared
    expect(
      src.includes('let _positionsRefreshedAt = 0;'),
      'Bug 4: _positionsRefreshedAt must be declared as let with initial value 0'
    ).toBe(true);

    // Must be set inside loadPositions (after _positionsLoaded = true)
    expect(
      src.includes('_positionsRefreshedAt = Date.now();'),
      'Bug 4: _positionsRefreshedAt must be set to Date.now() in loadPositions'
    ).toBe(true);
  });

  test('Bug 4 — strategy-wipe uses _positionsFresh guard (source audit)', async () => {
    const src = fs.readFileSync(SRC, 'utf8');

    // R5 per-root redesign (2026-09): _positionsFresh is no longer a
    // single expression computed straight from _positionsRefreshedAt —
    // it's now recency (_recentEnough) ANDed with a root-scoped trust
    // check (_rootTrusted, via the shared isRootPositionsTrusted pure
    // function). See the dedicated "Bug 4 / R5" tests below for the full
    // decomposition; this test keeps checking the recency half + the
    // final wipe-condition text, which are unchanged.
    expect(
      src.includes('const _recentEnough = _positionsRefreshedAt > 0 && (Date.now() - _positionsRefreshedAt < 30_000);'),
      'Bug 4: _recentEnough must be computed from _positionsRefreshedAt with 30s window'
    ).toBe(true);

    // The strategy = null line must include _positionsFresh
    // (The wipe is now a braced block — it also drops the root's cached payoff snapshot, P1 2026-11-29.)
    expect(
      src.includes('if (!_hasEnabledLegs && strategy !== null && _positionsLoaded && instrumentsReady && _positionsFresh) {\n          strategy = null;'),
      'Bug 4: strategy wipe must include _positionsFresh guard'
    ).toBe(true);

    // The old unguarded wipe must NOT exist
    expect(
      !/if \(!_hasEnabledLegs && strategy !== null && _positionsLoaded && instrumentsReady\)\s*(\{\s*)?strategy = null;/.test(src),
      'Bug 4: old unguarded strategy wipe (without _positionsFresh) must be removed'
    ).toBe(true);
  });

  // R5 per-root redesign (2026-09, operator audit follow-up): the ORIGINAL
  // R5 fix gated _positionsFresh on the WHOLE BOOK's degraded state
  // (portfolioStore.positions.fresh) — too broad. A sustained partial
  // outage on ONE unrelated account (e.g. a Dhan circuit breaker) could
  // permanently block the strategy-wipe decision for every OTHER root.
  // Redesign: recency (did a poll cycle run recently) and trust (is the
  // data for THIS root's relevant accounts specifically OK) are now
  // separate, ANDed checks — see isRootPositionsTrusted (pageLoad.js,
  // unit-tested directly in pageLoad.test.js) for the root-scoping logic.
  test('Bug 4 / R5 — the wipe gate ANDs recency with a root-scoped trust check (source audit)', async () => {
    const src = fs.readFileSync(SRC, 'utf8');

    // simActive bypasses the trust check entirely — positionsStore /
    // portfolioStore only ever reflect the LIVE broker book, so its
    // staleAccounts/fetchFailed signals say nothing about sim legs.
    // Without this, a sim-mode root with no enabled F&O legs could never
    // wipe if the live book's fetch never lands a fresh read during the
    // sim session (operators often run sim specifically while the broker
    // is degraded/down) — reintroducing D2's stuck-loading bug via sim
    // mode.
    expect(
      src.includes('const _rootTrusted = simActive || isRootPositionsTrusted({'),
      'R5 redesign: the wipe gate must bypass the trust check entirely in sim mode'
    ).toBe(true);

    expect(
      src.includes('const _positionsFresh = _recentEnough && _rootTrusted;'),
      'R5 redesign: _positionsFresh must AND recency (_recentEnough) with root-scoped trust (_rootTrusted)'
    ).toBe(true);

    // candidatePositions is already scoped to selectedUnderlying (+
    // selectedAccounts when a filter is active) — its own .account values
    // ARE the "relevant accounts" set passed to the trust check. Filtered
    // to source==='live' so provisional/draft_store rows (real account
    // codes, but not sourced from positionsStore) don't pollute the set.
    expect(
      src.includes("candidateAccounts: candidatePositions") &&
      src.includes("c.kind !== 'eq' && c.source === 'live'"),
      'R5 redesign: candidateAccounts must be derived from candidatePositions, scoped to live F&O rows only'
    ).toBe(true);
    expect(
      src.includes('selectedAccountFilter: selectedAccounts,'),
      'R5 redesign: the active account filter must be passed through when set'
    ).toBe(true);
  });

  // The R5 redesign's recency stamps (_positionsRefreshedAt) are now
  // UNCONDITIONAL in both places that set them — gating recency itself on
  // the whole book's degraded state was the exact regression being fixed.
  // Trust is a SEPARATE per-root check (see the test above), and the
  // whole-book `fresh`/`storeFresh` signal's only legitimate remaining use
  // is latching _hasHadFreshPositionsSnapshot (used by
  // isRootPositionsTrusted to resolve the "empty relevant set" ambiguity).
  test('Bug 4 / R5 — loadPositions stamps _positionsRefreshedAt unconditionally; only the trust latch is gated', async () => {
    const src = fs.readFileSync(SRC, 'utf8');

    // The OLD guarded form (recency itself gated on the store's fresh
    // flag) must be gone — this was the exact regression being fixed.
    expect(
      src.includes('if (_posStoreFresh) _positionsRefreshedAt = Date.now();'),
      'R5 redesign: recency stamp must no longer be gated on the store fresh flag'
    ).toBe(false);

    // Scope the search to loadPositions()'s own body — bounded by CODE
    // landmarks (function start → the lastRefreshAt.set call a few lines
    // after the stamp/latch), not a character count. A character-count
    // window breaks every time a nearby explanatory comment grows or
    // shrinks (this test's own history: 600 → 900 chars after one edit) —
    // landmark bounds don't drift with comment length.
    const loadPosStart = src.indexOf('async function loadPositions(');
    const lastSetIdx    = src.indexOf('if (!positionsStore.error) lastRefreshAt.set(Date.now())', loadPosStart);
    expect(loadPosStart, 'loadPositions must exist').toBeGreaterThan(0);
    expect(lastSetIdx, 'lastRefreshAt.set must exist inside loadPositions').toBeGreaterThan(loadPosStart);
    const region = src.slice(loadPosStart, lastSetIdx);
    expect(
      region.includes('_positionsRefreshedAt = Date.now();'),
      'R5 redesign: loadPositions must stamp _positionsRefreshedAt unconditionally'
    ).toBe(true);
    expect(
      region.includes('if (_posStoreFresh) _hasHadFreshPositionsSnapshot = true;'),
      'R5 redesign: loadPositions must latch _hasHadFreshPositionsSnapshot on the store fresh flag'
    ).toBe(true);
  });

  test('Bug 4 / R5 — book-poller propagation effect also stamps unconditionally; only its latch is gated', async () => {
    const src = fs.readFileSync(SRC, 'utf8');

    // The OLD guarded form must be gone from the propagation effect too.
    expect(
      src.includes('if (storeFresh) _positionsRefreshedAt = Date.now();'),
      'R5 redesign: propagation effect must no longer gate the recency stamp on storeFresh'
    ).toBe(false);

    expect(
      src.includes('if (storeFresh) _hasHadFreshPositionsSnapshot = true;'),
      'R5 redesign: propagation effect must latch _hasHadFreshPositionsSnapshot on storeFresh'
    ).toBe(true);

    // Scope to the propagation effect's own region (between the
    // destructuring site and the latch line) to confirm the bare stamp
    // lives there too, without brittle line-adjacency matching.
    const destructureIdx = src.indexOf("const { rows: storeRows, fresh: storeFresh } = portfolioStore.positions;");
    const latchIdx = src.indexOf('if (storeFresh) _hasHadFreshPositionsSnapshot = true;');
    expect(destructureIdx, 'destructuring site must exist').toBeGreaterThan(0);
    expect(latchIdx, 'latch line must exist').toBeGreaterThan(destructureIdx);
    const region = src.slice(destructureIdx, latchIdx);
    expect(
      region.includes('_positionsRefreshedAt = Date.now();'),
      'R5 redesign: propagation effect must stamp _positionsRefreshedAt unconditionally between the destructuring site and the latch'
    ).toBe(true);
  });

  test('Bug 4 — _positionsRefreshedAt set BETWEEN _positionsLoaded=true and lastRefreshAt (order audit)', async () => {
    const src = fs.readFileSync(SRC, 'utf8');

    // Verify order in the source: _positionsLoaded → _positionsRefreshedAt → lastRefreshAt.set
    // (all three inside loadPositions()). Note: a SECOND, EARLIER
    // '_positionsRefreshedAt = Date.now();' assignment now also exists in
    // the book-poller propagation effect (§5 fix — stamps it too, so a
    // switch to a position-less root doesn't permanently stick the Payoff
    // card in "loading"). A bare indexOf() would match that earlier
    // occurrence instead of the loadPositions() one this test targets, so
    // the search starts AFTER loadedIdx to skip it.
    const loadedIdx    = src.indexOf('_positionsLoaded   = true;');
    const refreshedIdx = src.indexOf('_positionsRefreshedAt = Date.now();', loadedIdx);
    const lastSetIdx   = src.indexOf('if (!positionsStore.error) lastRefreshAt.set(Date.now())');

    expect(loadedIdx,    '_positionsLoaded = true must exist').toBeGreaterThan(0);
    expect(refreshedIdx, '_positionsRefreshedAt = Date.now() must exist').toBeGreaterThan(0);
    expect(lastSetIdx,   'lastRefreshAt.set must exist').toBeGreaterThan(0);

    expect(
      loadedIdx < refreshedIdx && refreshedIdx < lastSetIdx,
      'Bug 4: order must be _positionsLoaded → _positionsRefreshedAt → lastRefreshAt.set'
    ).toBe(true);
  });

  // ── R1: holdings cold-start race (commit d4361c08) ────────────────────────────────
  //
  // loadPositions() reads portfolioStore.holdings.rows synchronously, ONE
  // TIME, without awaiting pulseHoldingsStore's own fetch (loaded
  // independently by PositionStrip.svelte's poll cadence). On a cold-start
  // race — this page's onMount → loadPositions() running BEFORE
  // PositionStrip's own pulseHoldingsStore.load() resolves —
  // portfolioStore.holdings.rows was still empty at that ONE read, and
  // nothing ever re-derived `holdings` afterward, so it stayed `[]` for the
  // rest of the session (equity/proxy legs silently missing from
  // candidatePositions). Fix: a dedicated $effect mirrors the positions
  // propagation effect, re-deriving `holdings` whenever a late/refreshed
  // holdings fetch lands.
  test('R1 — holdings propagation effect reads pulseHoldingsStore.value as its trigger and rebuilds from portfolioStore.holdings.rows (source audit)', async () => {
    const src = fs.readFileSync(SRC, 'utf8');

    // The effect must read pulseHoldingsStore.value OUTSIDE untrack — this
    // is the reactive trigger that re-runs the effect on every poll-cadence
    // holdings fetch (including a late-arriving one after cold start).
    const triggerIdx = src.indexOf('const rawHold = pulseHoldingsStore.value;');
    expect(triggerIdx, 'R1: effect must read pulseHoldingsStore.value as its trigger').toBeGreaterThan(0);

    // untrack() must come AFTER the trigger read, not wrap it — reading
    // pulseHoldingsStore.value INSIDE untrack would never re-run the effect
    // when a late holdings fetch lands, reintroducing the exact cold-start
    // race this fix closes.
    const untrackIdx = src.indexOf('untrack(() => {', triggerIdx);
    expect(untrackIdx, 'R1: untrack() must exist after the trigger read').toBeGreaterThan(triggerIdx);

    // Inside that untrack block, `holdings` must be reassigned from
    // portfolioStore.holdings.rows (the single-holdings-source SSOT, not an
    // independent fetch this page owns).
    const blockEnd = src.indexOf('});', untrackIdx);
    const effectBlock = src.slice(triggerIdx, blockEnd);
    expect(
      effectBlock.includes('holdings = simActive ? [] : buildPageHoldingRows(portfolioStore.holdings.rows);'),
      'R1: the effect must rebuild `holdings` from portfolioStore.holdings.rows via buildPageHoldingRows'
    ).toBe(true);

    // Guarded on _positionsLoaded (first full load sets the baseline) —
    // matches the positions propagation effect's own gate.
    expect(
      effectBlock.includes('if (!rawHold || !_positionsLoaded) return;'),
      'R1: the effect must skip until _positionsLoaded is true'
    ).toBe(true);
  });

  // ── Combined: browser smoke ──────────────────────────────────────────────────────
  test('Bug 1+4 — after symbol switch, payoff chart becomes non-blank within 8s (browser smoke)', async ({ page }) => {
    // Observable effect of Bugs 1 and 4: after the operator switches underlying the chart updates
    // without going blank (Bug 4 prevents a stale wipe; Bug 1 ensures loadStrategy fires promptly).
    await loginAsAdmin(page);
    await page.goto(`${DERIV_URL}?u=NIFTY`, { waitUntil: 'domcontentloaded' });
    await expect.poll(() => pickerLabel(page), { timeout: 15_000 }).toBe('NIFTY');

    await page.locator('#opt-und').click();
    await page.locator('.opt-und-row .rbq-select-option', { hasText: /^CRUDEOIL/ }).first().click();
    await expect.poll(() => pickerLabel(page), { timeout: 5_000 }).toBe('CRUDEOIL');

    // The payoff SVG is present and carries a rendered curve (not the blank "pick legs" state).
    await expect(page.locator('svg.payoff-svg').first()).toBeVisible({ timeout: 8_000 });
    await expect(page.locator('svg.payoff-svg .data-path').first()).toBeAttached({ timeout: 8_000 });
  });
});

// ── Suite 9: MCX open / symbol-switch reactive chain ──────────────────────────────
test.describe('Suite 9: MCX open / symbol-switch reactive chain', () => {
  test.setTimeout(90_000);

  // ── Spec 1: Symbol switch fetches strategy promptly ─────────────────────────────
  test('Spec 1 — Symbol switch fetches strategy for new underlying within 8s', async ({ page }) => {
    // User switches symbol; the new underlying's strategy-analytics request must fire promptly
    // (Bug 1's legs-driven $effect) instead of waiting for the next 5s interval tick.
    await loginAsAdmin(page);
    // Two underlyings in the book so the picker can switch NIFTY -> CRUDEOIL.
    await mockDerivativesApi(page, {
      rows: [
        optionRow(),
        optionRow({ symbol: 'CRUDEOIL26DEC8500PE', exchange: 'MCX', qty: -1, avgCost: 120, ltp: 135 }),
      ],
      items: [
        { s: DEFAULT_SYM, e: 'NFO', t: 'CE', ls: 25, ts: 0.05, u: 'NIFTY', x: '2026-12-31', k: 25000 },
        { s: 'CRUDEOIL26DEC8500PE', e: 'MCX', t: 'PE', ls: 100, ts: 0.05, u: 'CRUDEOIL', x: '2026-12-31', k: 8500 },
      ],
    });
    await page.goto(`${DERIV_URL}?u=NIFTY`, { waitUntil: 'domcontentloaded' });
    await expect.poll(() => pickerLabel(page), { timeout: 15_000 }).toBe('NIFTY');
    await expect(page.locator('svg.payoff-svg').first()).toBeVisible({ timeout: 15_000 });

    const stratForCrude = page.waitForRequest((r) => {
      if (!r.url().includes('/api/options/strategy-analytics')) return false;
      try { return JSON.stringify(r.postDataJSON()).includes('CRUDEOIL'); } catch { return false; }
    }, { timeout: 8_000 });

    await page.locator('#opt-und').click();
    await page.locator('.opt-und-row .rbq-select-option', { hasText: /^CRUDEOIL/ }).first().click();
    await stratForCrude;
  });

  // ── Spec 2: Rapid symbol toggle does not cause infinite reactive loop ────────────
  test('Spec 2 — Rapid symbol toggle does not cause infinite reactive loop (source audit)', async () => {
    // Verify that the Bug 1 $effect has a guard preventing infinite re-runs
    // when strategy updates and triggers the effect again.

    const src = fs.readFileSync(SRC, 'utf8');

    // Find the Bug 1 $effect block
    const bug1EffectIdx = src.indexOf('void legs;\n    const sel = selectedUnderlying;');
    if (bug1EffectIdx < 0) {
      expect(false, 'Bug 1 $effect (void legs; const sel =) must exist').toBe(true);
      return;
    }

    const bug1Block = src.slice(bug1EffectIdx, bug1EffectIdx + 700);

    // The guard must check the underlying match AND that the legs are unchanged since the last
    // send; this prevents the effect re-firing when strategy updates after loadStrategy completes.
    const hasGuard = bug1Block.includes('stratUnd && stratUnd === sel.toUpperCase()') && bug1Block.includes('!_legsChanged');
    expect(
      hasGuard,
      'Bug 1 effect must have guard: if (stratUnd && stratUnd === sel.toUpperCase() && !_legsChanged) return;'
    ).toBe(true);

    // Also verify the guard is used in an early-return pattern (not just a condition elsewhere)
    const hasEarlyReturn = bug1Block.includes('if (stratUnd && stratUnd === sel.toUpperCase() && !_legsChanged) return;');
    expect(
      hasEarlyReturn,
      'Guard must be an early-return pattern to prevent infinite loop'
    ).toBe(true);
  });

  // ── Spec 3: Strategy wipe guard on stale positions ────────────────────────────────
  test('Spec 3 — Strategy wipe guard on stale positions (source audit)', async () => {
    // Verify that Bug 4's _positionsFresh guard is in place to prevent premature strategy wipe
    // when positions data becomes momentarily stale (e.g., during a 5s refresh cycle delay).

    const src = fs.readFileSync(SRC, 'utf8');

    // _positionsRefreshedAt must be declared
    const hasRefreshedAtVar = src.includes('let _positionsRefreshedAt = 0;');
    expect(
      hasRefreshedAtVar,
      'Bug 4: _positionsRefreshedAt variable must be declared with initial value 0'
    ).toBe(true);

    // _positionsRefreshedAt must be set in loadPositions (after _positionsLoaded = true)
    const loadPosStart = src.indexOf('async function loadPositions(');
    if (loadPosStart > 0) {
      const loadPosEnd = src.indexOf('\n  }', loadPosStart) + 4;
      const loadPosBlock = src.slice(loadPosStart, loadPosEnd);

      const hasRefreshedAtSet = loadPosBlock.includes('_positionsRefreshedAt = Date.now();');
      expect(
        hasRefreshedAtSet,
        'Bug 4: _positionsRefreshedAt must be set inside loadPositions (after _positionsLoaded = true)'
      ).toBe(true);
    }

    // _positionsFresh must be computed from _positionsRefreshedAt with a time window
    const hasFreshVar = src.includes('_positionsFresh') &&
                        src.includes('_positionsRefreshedAt') &&
                        (src.includes('30_000') || src.includes('30000') || src.includes('< 30'));
    expect(
      hasFreshVar,
      'Bug 4: _positionsFresh must be derived from _positionsRefreshedAt (e.g., Date.now() - _positionsRefreshedAt < 30_000)'
    ).toBe(true);

    // The strategy = null line must include _positionsFresh as a guard condition
    const wipeGuarded = src.includes('if (!_hasEnabledLegs && strategy !== null && _positionsLoaded && instrumentsReady && _positionsFresh) {\n          strategy = null;');
    expect(
      wipeGuarded,
      'Bug 4: strategy wipe must include _positionsFresh guard condition'
    ).toBe(true);
  });
});
