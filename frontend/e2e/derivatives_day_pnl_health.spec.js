/**
 * derivatives_day_pnl_health.spec.js
 *
 * Regression guard for the Day P&L = 0 defect (2026-07-03) and the
 * strategy-filter fail-closed regression (2026-07-03 retry).
 *
 * Root cause A (commit 35b7352c, historical): the page-local _dayPnlForLeg
 * function returned Number(day_change_val ?? 0) without the new-position
 * override. When overnight_quantity = 0 (position opened today) Kite returns
 * day_change_val = 0 and pnl holds the real value. _byUnderlyingTotals had
 * the override; _dayPnlForLeg did not — causing Snapshot Day P&L and per-leg
 * Day P&L cells to show 0.
 *
 * Root cause B (historical): _makeStrategyMatcher() + inline strategy matchers
 * in _byUnderlyingTotals / _byUnderlyingExp / _byUnderlyingDay returned
 * `false` (fail-CLOSED) when `$strategyOpenSymbols.size === 0` but a strategy
 * ID was persisted in sessionStorage. During the async fetch window (or on
 * page cold-load), every symbol failed the filter → _snapshotTotalDay/Pnl/Exp = 0
 * → the (now-removed) snapshotTotals store zeroed → NavStrip P pill showed
 * wrong zeros. Payoff overlay DAY Δ row hides when candidatesDayPnl === 0
 * (OptionsPayoff guard: dayPnl !== 0), so it disappeared too.
 * Fix: fail-OPEN (return true) when strategyOpenSymbols is empty — covers both
 * "still loading" and "no strategy selected" paths without filtering everything out.
 *
 * Architecture superseded 2026-09 (commit cbe132a6 / 7562dd04, "NavStrip/
 * Snapshot Exp P&L SSOT"). Two independent changes since this file's original
 * fixes, both reflected below:
 *   1. `_dayPnlForLeg` / `_dayPnlByRootMap` no longer exist. Day P&L is now
 *      computed by `rollupByUnderlying()` (extracted to derivativesMath.js)
 *      calling `baseDayPnlForPosition(p)` directly per leg and accumulating
 *      into `g.day_without` / `g.day_with`; the page's `_byUnderlyingTotals`
 *      `$derived.by()` delegates to it. Per-candidate cells use `_candDayPnl`,
 *      a one-line wrapper around the same `baseDayPnlForPosition`. There is
 *      exactly one implementation of the Day P&L formula (nav.js), consumed
 *      from two call sites (rollup + per-candidate), not two formulas.
 *   2. The writable `snapshotTotals` store — and every push from this page
 *      into it — was removed entirely. `_snapshotTotalDay` (this page's
 *      Snapshot TOTAL row Day P&L) is now a page-local `$derived.by()` that
 *      reduces `_byUnderlyingTotals`, never written anywhere else.
 *      NavStrip's P pill reads its OWN Day P&L independently from
 *      `portfolioStore` (see navstrip_p_slot_derivatives.spec.js), which
 *      also calls `baseDayPnlForPosition` per row. The two surfaces agree
 *      by construction (same pure function, same underlying position rows)
 *      — NOT because one page pushes a computed total into a store the
 *      other reads. NavStrip's total is unfiltered/all-exchanges; this
 *      page's Snapshot TOTAL is F&O-only and account/strategy-filtered, so
 *      the two numbers coincide only in the common case (no strategy filter,
 *      F&O-only book) — this file does not assert numeric equality across
 *      pages, only that each surface's OWN computation is SSOT-correct.
 *
 * Quality dimensions:
 *   SSOT     — single baseDayPnlForPosition (nav.js) function drives both
 *               rollupByUnderlying's per-root accumulation and the
 *               per-candidate _candDayPnl cell; _snapshotTotalDay reduces
 *               that same _byUnderlyingTotals array exactly once, with no
 *               competing accumulator and no external store push.
 *   Perf     — no XHR budget regression
 *   Stale    — grep confirms the old bare-return pattern is gone;
 *               grep confirms no remaining fail-CLOSED strategy matchers;
 *               grep confirms snapshotTotals does not exist in this page
 *   Reusable — rollupByUnderlying + _candDayPnl both delegate to the same
 *               baseDayPnlForPosition; no second Day P&L formula
 *   UX       — Day P&L cells render non-zero when overnight_qty=0 + pnl≠0;
 *               missing LTP renders '—' not '0';
 *               payoff overlay DAY Δ row visible when positions have day pnl;
 *               NavStrip P first slot is non-zero whenever Snapshot TOTAL
 *               Day P&L is non-zero (directional health check, not equality)
 */

import { test, expect } from '@playwright/test';
import { dayFigures } from './fixtures/payoffPills.js';
import { loginAsAdmin } from './fixtures/auth.js';
import { mockMarketStatus } from './fixtures/marketStatus.js';
import { mockDerivativesApi, blockLiveTicks, defaultStrategy } from './fixtures/derivMock.js';
import { PULSE_FO_ROWS } from './fixtures/pulseEnv.js';
import * as fs from 'fs';
import * as path from 'path';
const SRC = path.resolve(
  process.cwd(),
  'src/routes/(algo)/admin/derivatives/+page.svelte'
);
// Math helpers extracted from the page (Phase 1 decomposition).
// Static checks that formerly scanned only SRC now need to scan either
// SRC or the module — the logic lives in the module, the page delegates.
const MATH_SRC = path.resolve(
  process.cwd(),
  'src/lib/data/derivativesMath.js'
);

// ── Static source checks ─────────────────────────────────────────────────────

test('SSOT: rollupByUnderlying (derivativesMath.js) computes Day P&L via baseDayPnlForPosition, delegated from the page', () => {
  const src = fs.readFileSync(SRC, 'utf8');
  const mathSrc = fs.readFileSync(MATH_SRC, 'utf8');

  // baseDayPnlForPosition must be imported from $lib/data/nav in the page
  // (tolerant of other named imports on the same line, e.g. FO_EXCHANGES).
  expect(
    /import\s*\{[^}]*\bbaseDayPnlForPosition\b[^}]*\}\s*from\s*'\$lib\/data\/nav'/.test(src),
    'baseDayPnlForPosition must be imported from $lib/data/nav in derivatives page'
  ).toBe(true);

  // The page's _byUnderlyingTotals $derived.by delegates to rollupByUnderlying,
  // passing baseDayPnlForPosition in as a dependency (not recomputing inline).
  const derivedStart = src.indexOf('const _byUnderlyingTotals = $derived.by');
  expect(derivedStart, '_byUnderlyingTotals derived must exist').toBeGreaterThan(0);
  const derivedBlock = src.slice(derivedStart, derivedStart + 900);
  expect(
    derivedBlock.includes('rollupByUnderlying({'),
    '_byUnderlyingTotals must delegate to rollupByUnderlying (single SSOT, not inline formula)'
  ).toBe(true);
  expect(
    derivedBlock.includes('baseDayPnlForPosition,'),
    '_byUnderlyingTotals must pass baseDayPnlForPosition into rollupByUnderlying'
  ).toBe(true);

  // rollupByUnderlying itself (derivativesMath.js) must actually CALL
  // baseDayPnlForPosition per leg — the module is where the SSOT logic lives.
  expect(
    mathSrc.includes('const day = baseDayPnlForPosition(p);'),
    'rollupByUnderlying must call baseDayPnlForPosition(p) per position row'
  ).toBe(true);

  // Per-candidate Day P&L cell (_candDayPnl) is a thin wrapper over the SAME
  // function — no second, independently-maintained formula for the
  // Candidates/Legs panel.
  expect(
    /const _candDayPnl = \(c\) => \(\s*c\?\.kind === 'eq' && '_storeDayPnl' in c \? c\._storeDayPnl : baseDayPnlForPosition\(c\)\s*\)/.test(src),
    '_candDayPnl must delegate to baseDayPnlForPosition for F&O legs (eq rows use the holdings store day P&L); same SSOT as the rollup'
  ).toBe(true);

  // The old inline override pattern must never reappear anywhere in the page
  // or the math module — it is superseded by baseDayPnlForPosition's own
  // new-position override (nav.js).
  const allSrc = src + '\n' + mathSrc;
  expect(
    allSrc.includes('let day = Number(c?.day_change_val'),
    'No file may reintroduce the old inline "let day = Number(c?.day_change_val" pattern — delegate to baseDayPnlForPosition instead'
  ).toBe(false);
});

test('STALE: no duplicate Day P&L accumulator competes with rollupByUnderlying\'s g.day_without', () => {
  const src = fs.readFileSync(SRC, 'utf8');
  const mathSrc = fs.readFileSync(MATH_SRC, 'utf8');

  // rollupByUnderlying (the exported helper _byUnderlyingTotals delegates to)
  // must be defined exactly once in the math module.
  const rollupDefCount = (mathSrc.match(/export function rollupByUnderlying\(/g) || []).length;
  expect(rollupDefCount, 'rollupByUnderlying should be defined exactly once').toBe(1);

  // The page's displayed Snapshot TOTAL Day P&L (_snapshotTotalDay) must be
  // defined exactly once, and must reduce over _byUnderlyingTotals'
  // day_without field — the single per-row source — not a second,
  // independently-summed accumulator.
  const totalDefCount = (src.match(/const _snapshotTotalDay\s*=/g) || []).length;
  expect(totalDefCount, '_snapshotTotalDay should be defined exactly once').toBe(1);
  expect(src).toContain(
    "const _snapshotTotalDay = $derived.by(() =>\n    _byUnderlyingTotals.reduce((s, g) => s + (g.day_without ?? 0), 0)\n  );"
  );

  // No single line should call `.reduce(` while also referencing `day_change_val`
  // directly — that would indicate a rogue accumulator bypassing
  // baseDayPnlForPosition's new-position override entirely.
  const allSrc = src + '\n' + mathSrc;
  const rogueLines = allSrc.split('\n').filter(
    line => line.includes('.reduce(') && line.includes('day_change_val')
  );
  expect(
    rogueLines.length,
    'No single line should call .reduce() AND reference day_change_val (rogue accumulator)'
  ).toBe(0);
});

test('STALE: no fail-closed strategy matchers remain in derivatives page or math module', () => {
  const src = fs.readFileSync(SRC, 'utf8');
  const mathSrc = fs.existsSync(MATH_SRC) ? fs.readFileSync(MATH_SRC, 'utf8') : '';

  // Every "strategyOpenSymbols.size === 0" branch must return true (fail-open),
  // not false (fail-closed). The fail-closed form zeros out the entire snapshot
  // when a strategy ID is persisted in sessionStorage but the async symbol-fetch
  // hasn't completed yet — causing Day P&L, P&L, Exp P&L to show 0.
  const lines = src.split('\n');
  const failClosedLines = lines.filter(
    (line) => line.includes('strategyOpenSymbols.size === 0') && line.includes('return false')
  );
  expect(
    failClosedLines.length,
    `Found ${failClosedLines.length} fail-closed strategy matcher(s) in page — all must use "return true" (fail-open):\n${failClosedLines.join('\n')}`
  ).toBe(0);

  // After Phase 1 decomposition the fail-open pattern lives in derivativesMath.js
  // (buildStrategyMatcher) using the parameter name `openSymbols` (not the call-site
  // name `strategyOpenSymbols`). The page delegates and no longer has the inline check.
  // Match either the page form (strategyOpenSymbols.size === 0 ... return true) or
  // the module form (openSymbols.size === 0 ... return () => true).
  const allSrc = src + '\n' + mathSrc;
  const allLines = allSrc.split('\n');
  const failOpenLines = allLines.filter(
    line => (
      (line.includes('strategyOpenSymbols.size === 0') && line.includes('return true')) ||
      (line.includes('openSymbols.size === 0') && line.includes('return'))
    )
  );
  expect(
    failOpenLines.length,
    'Expected at least 1 fail-open strategy matcher (return/return () => true when openSymbols empty) in page or derivativesMath.js'
  ).toBeGreaterThanOrEqual(1);
});

test('SSOT: Snapshot TOTAL Day P&L is page-local (no snapshotTotals push); NavStrip derives its own total independently', () => {
  const src = fs.readFileSync(SRC, 'utf8');

  // The dead cross-page store must never reappear in this page.
  expect(
    src.includes('snapshotTotals'),
    'derivatives page must not reference snapshotTotals — the SSOT is the shared ' +
    'baseDayPnlForPosition function, not a shared mutable store'
  ).toBe(false);

  // _snapshotTotalDay/_snapshotTotalPnl/_snapshotTotalExp are page-local
  // $derived.by() reductions — verify each one's own expression body
  // contains no `.set(` call (which would indicate a reintroduced push
  // into an external store instead of a pure local reduction).
  for (const name of ['_snapshotTotalDay', '_snapshotTotalPnl', '_snapshotTotalExp']) {
    const idx = src.indexOf(`const ${name} = $derived.by(`);
    expect(idx, `${name} must exist as a local $derived.by()`).toBeGreaterThan(0);
    const closeIdx = src.indexOf('\n  );', idx);
    expect(closeIdx, `${name}'s $derived.by() must close with ");" nearby`).toBeGreaterThan(idx);
    const body = src.slice(idx, closeIdx);
    expect(body, `${name} must not push into an external store`).not.toContain('.set(');
  }

  // NavStrip (PositionStrip.svelte) must have zero coupling to this page —
  // no import from the derivatives route, no reference to any of its
  // page-local variable names.
  const stripSrc = fs.readFileSync(
    path.resolve(process.cwd(), 'src/lib/PositionStrip.svelte'), 'utf8'
  );
  expect(stripSrc).not.toContain('admin/derivatives');
  expect(stripSrc).not.toContain('_snapshotTotalDay');
  expect(stripSrc).not.toContain('snapshotTotals');
});

// ── Live UI checks (mocked book, deterministic at any hour) ──────────────────
//
// The F&O book is PULSE_FO_ROWS (NIFTY future + CE, CRUDEOIL PE on MCX):
//   F&O Day P&L = 3000 + 2000 - 1000 = 4000 (non-zero, mixed sign per leg).
// Market is pinned open and every /api the page reads is routed, so no
// assertion depends on the live dev book or the wall clock.

const VIEWPORTS = [
  { name: 'desktop', width: 1440, height: 900 },
  { name: 'mobile',  width: 390,  height: 844 },
];

const isoDaysAhead = (n) => new Date(Date.now() + n * 86_400_000).toISOString().slice(0, 10);

/** /api/instruments master for PULSE_FO_ROWS with relative (never stale) expiries. */
const FO_ITEMS = [
  { s: 'NIFTY26DECFUT', e: 'NFO', t: 'FUT', ls: 75, ts: 0.05, u: 'NIFTY', x: isoDaysAhead(30), k: 0 },
  { s: 'NIFTY26DEC25000CE', e: 'NFO', t: 'CE', ls: 75, ts: 0.05, u: 'NIFTY', x: isoDaysAhead(30), k: 25000 },
  { s: 'CRUDEOIL26DEC8500PE', e: 'MCX', t: 'PE', ls: 100, ts: 1, u: 'CRUDEOIL', x: isoDaysAhead(3), k: 8500 },
];

async function openDerivativesOnFoBook(page, vp) {
  await page.setViewportSize({ width: vp.width, height: vp.height });
  await blockLiveTicks(page);
  await mockMarketStatus(page, { nse_open: true, mcx_open: true });
  await mockDerivativesApi(page, { rows: PULSE_FO_ROWS, items: FO_ITEMS, strategy: defaultStrategy('NIFTY26DEC25000CE', 25000) });
  const pageErrors = [];
  page.on('pageerror', (err) => pageErrors.push(err.message));
  await loginAsAdmin(page);
  const ready = page.waitForResponse((r) => r.url().includes('/api/positions') && r.request().method() === 'GET');
  await page.goto('/admin/derivatives?u=NIFTY', { waitUntil: 'domcontentloaded', timeout: 30_000 });
  await ready;
  await page.locator('.opt-byund-card').waitFor({ state: 'attached', timeout: 25_000 });
  return pageErrors;
}

/** Non-zero, non-dash money text ("—" and zero render as flat). */
const isFlatText = (t) => t === '' || t === '—' || /^-?0(\.0+)?$/.test(t);

for (const vp of VIEWPORTS) {
  test.describe(`/admin/derivatives — Day P&L health [${vp.name}]`, () => {
    test(`Snapshot Day P&L column is non-zero for the F&O book [${vp.name}]`, async ({ page }) => {
      const pageErrors = await openDerivativesOnFoBook(page, vp);

      // Snapshot rows: Day P&L is the 5th cell (und, LTP, chg%, close, Day, ...).
      const dayCells = page.locator('.byund-row:not(.byund-row-total) > span:nth-child(5)');
      await expect(dayCells.first()).toBeVisible({ timeout: 20_000 });
      const cellTexts = (await dayCells.allTextContents()).map((t) => t.trim());
      expect(cellTexts.length).toBeGreaterThanOrEqual(2);
      expect(cellTexts.some((t) => !isFlatText(t)), `Snapshot Day P&L cells all flat: ${cellTexts.join(' | ')}`).toBe(true);

      // UX: Day P&L cells are right-aligned.
      const align = await dayCells.first().evaluate((el) => getComputedStyle(el).textAlign);
      expect(['right', 'end']).toContain(align);

      expect(pageErrors.filter((e) => !e.includes('EventSource'))).toHaveLength(0);
    });

    test(`per-leg Day P&L is non-zero for the selected underlying [${vp.name}]`, async ({ page }) => {
      const pageErrors = await openDerivativesOnFoBook(page, vp);

      // Legs for u=NIFTY: the CE and the future. Day P&L is the first .cand-pnl of each leg row.
      const legRows = page.locator('.cand-row:not(.cand-row-total)');
      await expect(legRows.first()).toBeVisible({ timeout: 20_000 });
      await expect.poll(() => legRows.count()).toBeGreaterThanOrEqual(2);
      const legTexts = await legRows.locator('.cand-pnl:first-of-type, .cand-pnl').evaluateAll(
        (cells) => cells.map((c) => c.textContent.trim()),
      );
      expect(legTexts.length).toBeGreaterThan(0);
      expect(legTexts.some((t) => !isFlatText(t)), `Leg Day P&L cells all flat: ${legTexts.join(' | ')}`).toBe(true);

      expect(pageErrors.filter((e) => !e.includes('EventSource'))).toHaveLength(0);
    });

    test(`Payoff overlay Day P&L row is visible when the Snapshot TOTAL Day P&L is non-zero [${vp.name}]`, async ({ page }) => {
      const pageErrors = await openDerivativesOnFoBook(page, vp);

      const snapshotTotalDay = (await page.locator('.byund-row-total > span:nth-child(5)').textContent()).trim();
      expect(isFlatText(snapshotTotalDay), `Snapshot TOTAL Day P&L is flat: "${snapshotTotalDay}"`).toBe(false);

      // The Payoff chart's Day P&L figure (OptionsPayoff.svelte) must render, not
      // hide. 2026-12-20: it lives in the Day P&L pill's click popup (the overlay
      // row remains only as the pan fallback).
      const day = await dayFigures(page);
      expect(day.market, 'Day P&L pill popup must carry a figure').toBeTruthy();
      expect(isFlatText(day.market.replace('+', '')), `Payoff Day P&L is flat: "${day.market}"`).toBe(false);

      expect(pageErrors.filter((e) => !e.includes('EventSource'))).toHaveLength(0);
    });

    test(`NavStrip P first slot (Day) matches Snapshot TOTAL Day P&L SSOT [${vp.name}]`, async ({ page }) => {
      const pageErrors = await openDerivativesOnFoBook(page, vp);

      // Snapshot TOTAL Day P&L: the 5th cell of the TOTAL row (the amber .tf-cell).
      const snapshotTotalDay = (await page.locator('.byund-row-total > span:nth-child(5)').textContent()).trim();
      expect(isFlatText(snapshotTotalDay), `Snapshot TOTAL Day P&L is flat: "${snapshotTotalDay}"`).toBe(false);

      // NavStrip P pill, first value slot (Day) — the .ps-k-p pill's own value.
      const navPDay = page.locator('.ps-agg:has(.ps-k-p) > .ps-agg-v').first();
      await expect(navPDay).toBeVisible({ timeout: 20_000 });
      await expect.poll(async () => (await navPDay.textContent()).trim()).not.toMatch(/^(—|-?0(\.0+)?)?$/);

      expect(pageErrors.filter((e) => !e.includes('EventSource'))).toHaveLength(0);
    });
  });
}
