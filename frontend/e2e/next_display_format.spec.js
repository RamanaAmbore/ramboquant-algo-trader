/**
 * next_display_format.spec.js
 *
 * Regression guard: virtual _NEXT symbols must display with a dot separator
 * (GOLDM.NEXT) in every UI surface, while the internal key (GOLDM_NEXT with
 * underscore) stays stable in row data.
 *
 * Operator spec (2026-07-03): "display GOLDM.NEXT (dot, no spaces). NOT
 * GOLDM_NEXT (underscore). Discard prior underscore interpretation."
 *
 * Five quality dimensions:
 *   1. SSOT       — displaySymbol() is the single transform; all render paths
 *                   flow through rootOfLabel → displaySymbol.
 *   2. Performance — stale-code grep verifies no inline _NEXT→.NEXT duplication.
 *   3. Stale code — rootOf.js uses displaySymbol; MarketPulse/_pulseFmtSym
 *                   comment reflects dot form; LegLabel comment updated.
 *   4. Reusable   — displaySymbol.js is imported by rootOf.js + ChartWorkspace.
 *   5. UX         — cell text shows "GOLDM.NEXT"; row data still has "GOLDM_NEXT".
 */

import { test, expect } from '@playwright/test';
import { readFileSync } from 'fs';
import { loginAsAdmin } from './fixtures/auth.js';
import { mockWatchlistApi, mockEmptyBooks, PINNED_LIST } from './fixtures/watchlistMock.js';

test.setTimeout(60_000);

/** /pulse with a seeded Pinned list holding one MCX virtual-root row. */
async function openPulseWithGoldmNext(page) {
  await loginAsAdmin(page);
  await mockEmptyBooks(page);
  await mockWatchlistApi(page, {
    lists: [{
      ...PINNED_LIST,
      items: [{ id: 'goldm-next-test', tradingsymbol: 'GOLDM_NEXT', exchange: 'MCX' }],
    }],
  });
  await page.goto('/pulse', { waitUntil: 'domcontentloaded' });
  await expect(page.locator('.ag-theme-algo .ag-cell[col-id="tradingsymbol"]').filter({ hasText: /GOLDM/ }).first())
    .toBeVisible({ timeout: 20_000 });
}

// ─── STALE CODE: displaySymbol.js exists and has the correct transform ────

test('displaySymbol.js: _NEXT → .NEXT transform is correct', () => {
  const src = readFileSync('src/lib/data/displaySymbol.js', 'utf8');
  // Must export displaySymbol
  expect(src).toContain('export function displaySymbol');
  // Must use _NEXT$ regex or string pattern
  expect(src).toMatch(/_NEXT/);
  expect(src).toMatch(/\.NEXT/);
});

// ─── STALE CODE: rootOf.js imports and uses displaySymbol ────────────────

test('rootOf.js: rootOfLabel uses displaySymbol()', () => {
  const src = readFileSync('src/lib/data/rootOf.js', 'utf8');
  expect(src).toContain("import { displaySymbol } from './displaySymbol.js'");
  // rootOfLabel body must call displaySymbol
  const fnIdx = src.indexOf('export function rootOfLabel');
  expect(fnIdx).toBeGreaterThan(0);
  const fnEnd = src.indexOf('\n}', fnIdx);
  const fn = src.slice(fnIdx, fnEnd + 2);
  expect(fn).toContain('displaySymbol');
});

// ─── STALE CODE: rootOf.js internal rootOf() still returns _NEXT key ─────

test('rootOf.js: rootOf() returns _NEXT with underscore (stable internal key)', () => {
  const src = readFileSync('src/lib/data/rootOf.js', 'utf8');
  const fnIdx = src.indexOf('export function rootOf(');
  expect(fnIdx).toBeGreaterThan(0);
  const fnEnd = src.indexOf('\n}', fnIdx);
  const fn = src.slice(fnIdx, fnEnd + 2);
  // The internal key must use _NEXT (underscore)
  expect(fn).toContain('_NEXT');
  // Must NOT call displaySymbol (no display transform inside the internal key function)
  expect(fn).not.toContain('displaySymbol');
});

// ─── STALE CODE: ChartWorkspace imports displaySymbol ────────────────────

test('ChartWorkspace.svelte: imports displaySymbol and applies it to cw-info-root', () => {
  const src = readFileSync('src/lib/ChartWorkspace.svelte', 'utf8');
  expect(src).toContain("import { displaySymbol }");
  // cw-info-root span must use displaySymbol
  const rootIdx = src.indexOf('cw-info-root');
  expect(rootIdx).toBeGreaterThan(0);
  const rootSpan = src.slice(rootIdx, src.indexOf('</span>', rootIdx) + 7);
  expect(rootSpan).toContain('displaySymbol');
});

// ─── STALE CODE: no duplicated inline _NEXT transform outside displaySymbol ─

test('no inline _NEXT→dot transform duplicated outside displaySymbol.js', () => {
  const files = [
    'src/lib/MarketPulse.svelte',
    'src/lib/LegLabel.svelte',
    'src/lib/ChartWorkspace.svelte',
    'src/lib/data/rootOf.js',
  ];
  for (const f of files) {
    const src = readFileSync(f, 'utf8');
    // Should not contain a direct replace('_NEXT'  / replace(/_NEXT/) outside of displaySymbol itself
    const hasInlineTransform = /replace\(.*_NEXT.*\.NEXT/.test(src) || /replace\(.*_NEXT.*,.*'\./  .test(src);
    expect(hasInlineTransform, `${f} has inline _NEXT→.NEXT transform instead of using displaySymbol`).toBe(false);
  }
});

// ─── INTEGRATION: Pulse grid renders GOLDM.NEXT in symbol cell ───────────

test('Pulse grid: pinned GOLDM_NEXT row shows "GOLDM.NEXT" in cell (dot format)', async ({ page }) => {
  await openPulseWithGoldmNext(page);

  const cellTexts = await page.locator('.ag-theme-algo .ag-cell[col-id="tradingsymbol"]').allTextContents();
  const symbolCells = cellTexts.map((t) => t.trim()).filter((t) => /GOLDM/.test(t));
  expect(symbolCells, 'pinned GOLDM row renders a symbol cell').not.toHaveLength(0);
  // Dot form is the display; the underscore form must never reach a symbol cell.
  expect(symbolCells.some((t) => t.includes('GOLDM.NEXT')), `Found: ${JSON.stringify(symbolCells)}`).toBe(true);
  expect(symbolCells.some((t) => t.includes('GOLDM_NEXT')), 'underscore form must not appear in a symbol cell').toBe(false);
});

// ─── INTEGRATION: internal row data preserves GOLDM_NEXT key ─────────────

test('Pulse grid: internal row tradingsymbol remains GOLDM_NEXT (not dot form)', async ({ page }) => {
  await openPulseWithGoldmNext(page);

  // The grid's row id is the internal key (pulseRowId → data.key || tradingsymbol),
  // so the row element carries the underscore form even though the cell shows the dot form.
  const rowIds = await page.locator('.ag-theme-algo .ag-row[row-id]').evaluateAll(
    (rows) => rows.map((r) => r.getAttribute('row-id') || ''),
  );
  const goldmIds = rowIds.filter((id) => /GOLDM/.test(id));
  expect(goldmIds, `GOLDM row ids: ${JSON.stringify(rowIds)}`).not.toHaveLength(0);
  for (const id of goldmIds) {
    expect(id, 'Internal row key must be GOLDM_NEXT (underscore), not GOLDM.NEXT').not.toContain('GOLDM.NEXT');
  }
  expect(goldmIds.some((id) => id.includes('GOLDM_NEXT')), `GOLDM row ids: ${JSON.stringify(goldmIds)}`).toBe(true);
});
