/**
 * day_pnl_market_pulse_pinned_rows.spec.js
 *
 * Regression guard for MarketPulse per-account Day P&L sourcing (2026-09-24):
 * Pinned per-account summary rows now read Day P&L from positionsDayPnlStore.byAccount
 * (uppercase-normalized key) instead of the backend's day_change_val. This ensures
 * per-account rows and the pinned TOTAL row always reconcile — both draw from the
 * exact same live-tick-adjusted aggregate.
 *
 * Quality dimensions:
 *   SSOT   — day_pnl sourced from positionsDayPnlStore.byAccount[...toUpperCase()];
 *            day_change_percentage computed via dayChangePct(day_pnl, day_prev_val);
 *            no fallback to backend day_change_val
 *   Perf   — no XHR budget regression on /pulse cold-load
 *   Stale  — positionsSummaryData re-sourcing stays within $derived.by block
 *   Reuse  — same store pattern already used for holdings summary
 *   UX     — per-account rows sum to the pinned TOTAL row in real-time
 */

import { test, expect } from '@playwright/test';
import { loginAsAdmin } from './fixtures/auth.js';
import { mockPulseSurface } from './fixtures/pulseSurface.js';
import * as fs from 'fs';
import * as path from 'path';

const BASE = process.env.PLAYWRIGHT_BASE_URL || 'https://dev.ramboq.com';

const MP_SRC = path.resolve(
  process.cwd(),
  'src/lib/MarketPulse.svelte'
);

// ── Static source checks ──────────────────────────────────────────────────────

test('SSOT: MarketPulse positionsSummaryData reads day_pnl from positionsDayPnlStore.byAccount', () => {
  const src = fs.readFileSync(MP_SRC, 'utf8');

  // Locate positionsSummaryData $derived.by block
  const blockStart = src.indexOf('const positionsSummaryData = $derived.by(');
  expect(blockStart, 'positionsSummaryData $derived.by block must exist').toBeGreaterThan(0);

  const blockEnd = src.indexOf('\n  });', blockStart) + 6;
  // The row mapping moved (no behaviour change) to data/pulseDerivations.js
  // buildPositionsSummaryRows; MarketPulse's $derived hands the stores in.
  const derivSrc = fs.readFileSync(path.resolve(process.cwd(), 'src/lib/data/pulseDerivations.js'), 'utf8');
  const fnStart = derivSrc.indexOf('export function buildPositionsSummaryRows(');
  expect(fnStart, 'buildPositionsSummaryRows must exist').toBeGreaterThan(-1);
  const blockBody = src.slice(blockStart, blockEnd) + derivSrc.slice(fnStart, derivSrc.indexOf('\n}', fnStart));

  // Must read from positionsDayPnlStore.byAccount with an uppercased
  // account key. 2026-12 Wave 2 Fix 6 extracted `const acctKey =
  // String(r.account).toUpperCase();` as a shared local (reused for the
  // day_prev_val lookup below too), so the literal inline expression no
  // longer appears verbatim — check the extraction + both lookup sites.
  expect(
    blockBody.includes("const acctKey = String(r.account).toUpperCase();"),
    'positionsSummaryData must extract an uppercased acctKey local'
  ).toBe(true);
  expect(
    blockBody.includes('positionsDayPnlStore.byAccount[acctKey]'),
    'positionsSummaryData must source day_pnl from positionsDayPnlStore.byAccount[acctKey]'
  ).toBe(true);

  // Must use dayChangePct to recompute percentage
  expect(
    blockBody.includes('dayChangePct(day_pnl, day_prev_val)'),
    'day_change_percentage must be computed via dayChangePct(day_pnl, day_prev_val)'
  ).toBe(true);

  // 2026-12 Wave 2 Fix 6: day_prev_val is now sourced from
  // portfolioAggregates.prevMvByAccount (portfolioStore.svelte.js's own
  // positionPrevMv() formula) — the SAME denominator-defining store the
  // day_pnl numerator above already comes from — not the backend's own
  // `r.day_prev_val` pass-through, which could disagree with the
  // store's own prev_mv convention on an edge case (e.g. a brand-new
  // intraday position).
  expect(
    blockBody.includes('portfolioAggregates.prevMvByAccount?.[acctKey]'),
    'positionsSummaryData must source day_prev_val from portfolioAggregates.prevMvByAccount[acctKey]'
  ).toBe(true);
  expect(
    blockBody.includes('Number(r.day_prev_val)'),
    'positionsSummaryData must NOT read day_prev_val from the backend r.day_prev_val pass-through any more'
  ).toBe(false);

  // Must NOT use backend day_change_val directly for day_pnl
  const hasBkndDayVal = blockBody.includes('r.day_change_val');
  expect(
    hasBkndDayVal,
    'positionsSummaryData must NOT read day_pnl from backend r.day_change_val'
  ).toBe(false);
});

test('SSOT: MarketPulse imports dayChangePct from $lib/data/nav', () => {
  const src = fs.readFileSync(MP_SRC, 'utf8');

  expect(
    /import\s*\{[^}]*\bdayChangePct\b[^}]*\}\s*from\s*'\$lib\/data\/nav'/.test(src),
    'MarketPulse.svelte must import dayChangePct from $lib/data/nav'
  ).toBe(true);
});

test('SSOT: MarketPulse imports positionsDayPnlStore', () => {
  const src = fs.readFileSync(MP_SRC, 'utf8');

  expect(
    src.includes('positionsDayPnlStore'),
    'MarketPulse.svelte must import and use positionsDayPnlStore'
  ).toBe(true);
});

// ── Live UI checks ────────────────────────────────────────────────────────────


// ── Pinned TOTAL row bypasses symbol search/filter (2026-09 fix) ──────────
//
// ag-Grid's pinnedBottomRowData is immune to its own quick filter by
// design. Both MarketPulse.svelte and PerformancePage.svelte used to push
// the TOTAL row unconditionally, so a TOTAL computed from the FULL
// (unfiltered) row set kept showing even while the symbol search box had
// hidden every visible body row — a TOTAL that silently disagreed with
// what was on screen. Fix: hide the pinned TOTAL row entirely whenever
// `gridApi.isAnyFilterPresent()` is true (quick filter, column filter, or
// floating filter), re-applied via a grid-level `onFilterChanged`
// listener so it reacts immediately, not just on the next data poll.

test.describe('MarketPulse — pinned TOTAL row hides while a symbol filter is active', () => {
  test.setTimeout(90_000);

  test('Positions bucket: typing in the symbol search hides the pinned TOTAL row; clearing restores it', async ({ page }) => {
    await loginAsAdmin(page);
    await mockPulseSurface(page);

    // Relative goto (not the ${BASE} absolute-URL convention used by the
    // test above) — this test must exercise whatever build is under the
    // playwright config's own baseURL (local dev server by default), not
    // a separately-deployed dev.ramboq.com that may lag behind local edits.
    await page.goto('/pulse', { waitUntil: 'domcontentloaded', timeout: 30_000 });

    const positionsSection = page.locator('.mp-bucket-positions');
    await expect(positionsSection, 'the Positions bucket must mount').toBeAttached({ timeout: 25_000 });
    // Wait for the grid's body rows to actually paint before checking the
    // pinned TOTAL — ag-Grid populates asynchronously after the poll lands.
    await expect(positionsSection.locator('.ag-row').first(), 'Positions rows must paint').toBeVisible({ timeout: 20_000 });

    const pinnedRows = positionsSection.locator('.ag-floating-bottom .ag-row');
    const initialCount = await pinnedRows.count();
    expect(initialCount, 'pinned TOTAL row must be visible before any filter is applied').toBeGreaterThan(0);

    // Open the Positions card's inline symbol search and type a filter.
    const searchBtn = positionsSection.locator('button.grid-search-btn[aria-label="Toggle Positions symbol filter"]').first();
    await searchBtn.click();
    const searchInput = positionsSection.locator('input.grid-search-input').first();
    await searchInput.waitFor({ state: 'visible', timeout: 5_000 });
    await searchInput.fill('ZZZZ-NO-MATCH');

    await expect(pinnedRows, 'pinned TOTAL row must disappear while a symbol filter is active')
      .toHaveCount(0, { timeout: 5_000 });

    // Clear the filter — TOTAL must reappear.
    await searchInput.fill('');
    await expect(pinnedRows, 'pinned TOTAL row must reappear once the filter is cleared')
      .toHaveCount(initialCount, { timeout: 5_000 });
  });
});

// PerformancePage.svelte — static SSOT test, not a live-UI interaction.
//
// The ONLY mount point for PerformancePage.svelte is the public
// `/performance` route, and that route passes `showGridControls={false}`
// (src/routes/(public)/performance/+page.svelte), which hides the custom
// GridSearchButton entirely — so a live test driving the header search box
// (as written for MarketPulse above) would always skip, vacuously.
//
// The bug is still live-reachable today, though: `defaultColDef` sets
// `filter: true` on every column regardless of `showGridControls`, and
// ag-Grid renders its own column-filter funnel icon
// (`.ag-header-cell-filter-button`, confirmed present on the deployed
// public page) independent of that prop. A public visitor opening a
// column filter would hit the exact same "pinned TOTAL ignores the
// active filter" bug. Driving that ag-Grid v33 filter popup reliably
// from Playwright proved too brittle to land here, so this is a static
// source-code guard instead — it asserts the fix's wiring is present on
// both grids, matching the SSOT-test style already used at the top of
// this file.
test.describe('PerformancePage — pinned TOTAL row wiring (static SSOT guard)', () => {
  const PERF_SRC = fs.readFileSync(
    path.resolve(process.cwd(), 'src/lib/PerformancePage.svelte'),
    'utf-8'
  );

  test('positionsAllGrid registers onFilterChanged -> _applyPinnedTotal', () => {
    // Cap bumped 300 -> 1200 (pre-existing failure, unrelated to the
    // Holdings Breakdown height-cap fix below — confirmed by running
    // this exact assertion against the pre-fix source too) — the
    // 2026-10-17 `postSortRows` comment block between `makeGrid(` and
    // `onFilterChanged:` is ~1069 chars, past the original 300-char
    // lazy-match window, so the regex never reached the real text.
    expect(PERF_SRC).toMatch(
      /positionsAllGrid\s*=\s*makeGrid\([\s\S]{0,1200}?onFilterChanged:\s*\(\)\s*=>\s*_applyPinnedTotal\(positionsAllGrid,\s*_lastPositionsTotal\)/
    );
  });

  test('holdingsAllGrid registers onFilterChanged -> _applyPinnedTotal', () => {
    // 2026-11-29 (Holdings Breakdown height cap) — this onFilterChanged
    // became a block body so it could ALSO re-derive the capped-height
    // layout from the post-filter displayed row count (see
    // performance_historical_pnl.spec.js's "Holdings Breakdown height
    // cap" describe block); `_applyPinnedTotal` must still be the first
    // thing it calls, just no longer as a single implicit-return
    // expression.
    expect(PERF_SRC).toMatch(
      /holdingsAllGrid\s*=\s*makeGrid\([\s\S]{0,300}?onFilterChanged:\s*\(\)\s*=>\s*\{\s*_applyPinnedTotal\(holdingsAllGrid,\s*_lastHoldingsTotal\)/
    );
  });

  test('_applyPinnedTotal hides the TOTAL row whenever isAnyFilterPresent() is true', () => {
    expect(PERF_SRC).toContain(
      "gridApi.setGridOption('pinnedBottomRowData', gridApi.isAnyFilterPresent() ? [] : totalRows);"
    );
  });

  test('neither grid still writes pinnedBottomRowData directly, bypassing the filter guard', () => {
    expect(PERF_SRC).not.toMatch(/holdingsAllGrid\.setGridOption\('pinnedBottomRowData'/);
    expect(PERF_SRC).not.toMatch(/positionsAllGrid\.setGridOption\('pinnedBottomRowData'/);
  });
});
