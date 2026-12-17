/**
 * derivatives_legs_grid.spec.js
 *
 * Guards the CSS simplification pass on the Legs card grid and Exp Close
 * tab grid in /admin/derivatives. The operator complaint was "text not
 * clearly visible" — traced to multiple background layers stacking on
 * single cells (row bg + band tint + cell tint).
 *
 * Fix applied (2026-07-01):
 *   - .cand-row-long/short background-color → transparent
 *   - .expiry-band-netted background-color → transparent (left bar only)
 *   - .expiry-band-netted[data-pair-tint] background-color → transparent
 *   - .cand-pnl.cell-pos/neg capped at alpha 0.08
 *   - long/short hover unified to neutral rgba(34,211,238,0.05)
 *
 * Quality dimensions:
 *   SSOT     — single background layer per cell (source assertions)
 *   Perf     — no extra paint layers, no !important stacking
 *   Stale    — old multi-layer selectors are removed
 *   Reusable — assertions work for both Legs tab and Exp Close tab
 *   UX       — direction cue visible (left bar / right border), text
 *               contrast preserved (no bg wash over text)
 */

import { test, expect } from '@playwright/test';
import { loginAsAdmin } from './fixtures/auth.js';
import { blockLiveTicks, mockDerivativesApi, optionRow } from './fixtures/derivMock.js';
import * as fs from 'fs';
import * as path from 'path';

const DERIV_DIR = path.resolve(process.cwd(), 'src/routes/(algo)/admin/derivatives');
const SRC_PATH = path.join(DERIV_DIR, '+page.svelte');
// Row-level CSS moved into the extracted row component; the page keeps the
// TOTAL row + grid chrome. Static CSS guards read both files.
const ROW_PATH = path.join(DERIV_DIR, 'CandidateLegRow.svelte');
const rowSrc  = () => fs.readFileSync(ROW_PATH, 'utf8');
const pageSrc = () => fs.readFileSync(SRC_PATH, 'utf8');
const bothSrc = () => rowSrc() + '\n' + pageSrc();

function ruleBody(src, selector) {
  const idx = src.indexOf(selector);
  if (idx < 0) return null;
  return src.slice(idx, src.indexOf('}', idx) + 1).replace(/\/\*[\s\S]*?\*\//g, '');
}

// ── Static source assertions (no server required) ──────────────────────────

test('SSOT: cand-row-long/short carry no background-color tint of their own', () => {
  const src = bothSrc();

  // The old rgba tints must be gone.
  expect(src.includes('rgba(56,189,248,0.08)'), 'old long tint removed').toBe(false);
  expect(src.includes('rgba(251,146,60,0.08)'), 'old short tint removed').toBe(false);

  // Direction is encoded solely by the .cand-sym-acct::after bar; the only
  // plain `.cand-row-long`/`-short` rules left are the neutral :hover ones.
  const plain = /(^|\n)\s*\.cand-row-(long|short)\s*\{[^}]*\}/g;
  expect(src.match(plain) || [], 'no standalone .cand-row-long/short fill rule remains').toHaveLength(0);
  expect(src).toMatch(/\.cand-row-long:hover\s*\{\s*background:\s*(rgba\(34,211,238,0\.05\)|var\(--algo-cyan-05\))/);
  expect(src).toMatch(/\.cand-row-short:hover\s*\{\s*background:\s*(rgba\(34,211,238,0\.05\)|var\(--algo-cyan-05\))/);
});

test('SSOT: cand-row-long/short hover uses neutral cyan, not direction tint', () => {
  const src = bothSrc();
  expect(src.includes('rgba(56,189,248,0.16)'), 'old long hover tint removed').toBe(false);
  expect(src.includes('rgba(251,146,60,0.16)'), 'old short hover tint removed').toBe(false);
});

test('SSOT: expiry-band-netted base has no background-color fill', () => {
  const rule = ruleBody(rowSrc(), '.cand-row.expiry-band-netted {');
  expect(rule, 'expiry-band-netted base rule must exist').not.toBeNull();
  // The odd-row stripe shows through, so the rule sets no background at all.
  expect(/background(-color)?\s*:/.test(rule), 'expiry-band-netted base must not fill').toBe(false);
  expect(rule.includes('rgba(125, 145, 184, 0.08)'), 'old slate-blue fill must be gone').toBe(false);
});

test('SSOT: all expiry-band-netted pair-tint selectors are left bars with no fill', () => {
  const src = rowSrc();
  for (let i = 0; i <= 4; i++) {
    const block = ruleBody(src, `[data-pair-tint="${i}"]`);
    expect(block, `data-pair-tint="${i}" selector must exist`).not.toBeNull();
    expect(/background(-color)?\s*:/.test(block), `pair-tint ${i} must not fill the row`).toBe(false);
    expect(block.includes('inset 2px 0 0'), `pair-tint ${i} is a left inset bar`).toBe(true);
  }
});

test('SSOT: cand-pnl carries no background tint (sign is text colour only)', () => {
  const src = rowSrc();
  const rule = ruleBody(src, '.cand-pnl {');
  expect(rule, '.cand-pnl rule must exist').not.toBeNull();
  expect(/background(-color)?\s*:/.test(rule), 'cand-pnl must not tint its background').toBe(false);
  // No leftover scoped global tints with an alpha on cell-pos/neg.
  expect(/:global\(\.cand-pnl\.cell-(pos|neg)\)/.test(src + pageSrc())).toBe(false);
});

test('SSOT: direction cue still present via cand-sym-acct right border', () => {
  const src = rowSrc();
  expect(src.includes('.cand-row.cand-row-long  .cand-sym-acct::after'), 'long cue present').toBe(true);
  expect(src.includes('.cand-row.cand-row-short .cand-sym-acct::after'), 'short cue present').toBe(true);
  expect(src.includes('rgba(74, 222, 128, 0.85)'), 'long right-border green').toBe(true);
  expect(src.includes('rgba(248, 113, 113, 0.85)'), 'short right-border red').toBe(true);
});

test('Stale: no double-inset box-shadow on cand-row-long/short', () => {
  const src = rowSrc();
  expect(src.includes('inset -3px'), 'no double inset -3px bar anywhere in the row component').toBe(false);
  // The combined band selectors keep the single left bar only.
  const comb = ruleBody(src, '.cand-row.expiry-band-close.cand-row-long,');
  expect(comb, 'combined close rule').not.toBeNull();
  expect(comb.includes('inset -'), 'no right inset bar').toBe(false);
});

test('SSOT: TOTAL row amber bg preserved (canonical rollup anchor)', () => {
  const src = pageSrc();
  // Amber 22% is now the shared token (alias of the exact prior literal).
  const idx = src.indexOf('.cand-row.cand-row-total > span');
  const totalBlock = src.slice(src.indexOf('--algo-amber-22'), src.indexOf('--algo-amber-22') + 1200);
  expect(src.includes('linear-gradient(var(--algo-amber-22), var(--algo-amber-22))'), 'TOTAL row amber token preserved').toBe(true);
  expect(src.includes('--row-bg: var(--algo-amber-22);'), 'TOTAL row --row-bg amber').toBe(true);
  void idx; void totalBlock;
  const css = fs.readFileSync(path.resolve(process.cwd(), 'src/app.css'), 'utf8');
  expect(css).toMatch(/--algo-amber-22:\s*var\(--algo-amber-bg-strong\)/);
});

test('SSOT: legacy equity-close / commodity-close aliases have transparent background', () => {
  const src = rowSrc();
  const eq = ruleBody(src, '.cand-row.cand-row-equity-close {');
  expect(eq, 'cand-row-equity-close rule must exist').not.toBeNull();
  expect(eq.includes('background-color: transparent')).toBe(true);
  const com = ruleBody(src, '.cand-row.cand-row-commodity-close {');
  expect(com, 'cand-row-commodity-close rule must exist').not.toBeNull();
  expect(com.includes('background-color: transparent')).toBe(true);
});

// ── Browser-level contrast assertions ──────────────────────────────────────
// These run against dev.ramboq.com and require a logged-in session.


const VIEWPORTS = [
  { name: 'desktop', width: 1280, height: 800 },
  { name: 'mobile',  width: 390,  height: 844 },
];

for (const vp of VIEWPORTS) {
  test(`UX [${vp.name}]: cand-row background stays a dark opaque base (no bright wash over text)`, async ({ page }) => {
    await loginAsAdmin(page);
    await blockLiveTicks(page);
    await mockDerivativesApi(page, { rows: [optionRow({ qty: -1, avgCost: 150, ltp: 120 })] });
    await page.setViewportSize({ width: vp.width, height: vp.height });
    await page.goto('/admin/derivatives?u=NIFTY', { waitUntil: 'domcontentloaded' });

    // If no rows rendered (no positions), skip gracefully.
    await expect(page.locator('.cand-row:not(.cand-row-total)').first()).toBeVisible({ timeout: 20_000 });

    // Check the first visible non-total row.
    const firstRow = page.locator('.cand-row:not(.cand-row-total)').first();

    // Since the pinned-column opacity fix, a row paints an OPAQUE dark base
    // (--grid-pin-bg-base) plus tint layers. The invariant that still guards
    // "text not clearly visible": the base stays dark and any tint layer
    // brighter than a faint 0.10 wash must itself be a dark colour.
    const { bg, img } = await firstRow.evaluate((el) => {
      const cs = getComputedStyle(el);
      return { bg: cs.backgroundColor, img: cs.backgroundImage };
    });
    const luma = (r, g, b) => 0.299 * r + 0.587 * g + 0.114 * b;
    const base = bg.match(/rgba?\((\d+),\s*(\d+),\s*(\d+)/);
    expect(base, `parsable row bg: ${bg}`).toBeTruthy();
    expect(luma(+base[1], +base[2], +base[3]), `row base must stay dark: ${bg}`).toBeLessThanOrEqual(80);
    for (const m of img.matchAll(/rgba\((\d+),\s*(\d+),\s*(\d+),\s*([\d.]+)\)/g)) {
      const a = parseFloat(m[4]);
      if (a > 0.10 && !(a === 0.22 /* TOTAL amber is its own canonical rollup anchor */)) {
        expect(luma(+m[1], +m[2], +m[3]), `tint layer ${m[0]} above 0.10 alpha must be dark`).toBeLessThanOrEqual(60);
      }
    }
  });

  test(`UX [${vp.name}]: cand-pnl cell-pos/neg computed alpha ≤ 0.10`, async ({ page }) => {
    await loginAsAdmin(page);
    await blockLiveTicks(page);
    await mockDerivativesApi(page, { rows: [optionRow({ qty: -1, avgCost: 150, ltp: 120 })] });
    await page.setViewportSize({ width: vp.width, height: vp.height });
    await page.goto('/admin/derivatives?u=NIFTY', { waitUntil: 'domcontentloaded' });

    // If no P&L cells with positive/negative colour, skip gracefully.
    await expect(page.locator('.cand-row:not(.cand-row-total)').first()).toBeVisible({ timeout: 20_000 });
    const posCells = await page.locator('.cand-pnl.cell-pos').count();
    const negCells = await page.locator('.cand-pnl.cell-neg').count();
    expect(posCells + negCells, 'mocked leg has a signed P&L cell').toBeGreaterThan(0);

    const selector = posCells > 0 ? '.cand-pnl.cell-pos' : '.cand-pnl.cell-neg';
    const cell = page.locator(selector).first();

    const bg = await cell.evaluate(el => getComputedStyle(el).backgroundColor);
    if (bg === 'rgba(0, 0, 0, 0)' || bg === 'transparent') return;

    const match = bg.match(/rgba?\((\d+),\s*(\d+),\s*(\d+)(?:,\s*([\d.]+))?\)/);
    if (!match) return;

    const alpha = match[4] !== undefined ? parseFloat(match[4]) : 1;
    expect(alpha, `cand-pnl bg alpha must be ≤ 0.10 — got ${alpha} for bg: ${bg}`).toBeLessThanOrEqual(0.10);
  });

  test(`UX [${vp.name}]: cand-sym text color luma ≥ 150 (readable against dark bg)`, async ({ page }) => {
    // Threshold is 150 (not 200): algo palette CE #4ade80 luma≈173, PE
    // #f87171 luma≈155 — both above 150 but not 200. Using 200 would
    // reject intentional directional colours from the canonical palette.
    await loginAsAdmin(page);
    await blockLiveTicks(page);
    await mockDerivativesApi(page, { rows: [optionRow({ qty: -1, avgCost: 150, ltp: 120 })] });
    await page.setViewportSize({ width: vp.width, height: vp.height });
    await page.goto('/admin/derivatives?u=NIFTY', { waitUntil: 'domcontentloaded' });

    await expect(page.locator('.cand-sym').first()).toBeVisible({ timeout: 20_000 });

    const color = await page.locator('.cand-sym').first().evaluate(el => getComputedStyle(el).color);
    const match = color.match(/rgba?\((\d+),\s*(\d+),\s*(\d+)/);
    if (!match) return;

    const [r, g, b] = [parseInt(match[1]), parseInt(match[2]), parseInt(match[3])];
    // ITU-R 601 luma proxy
    const luma = 0.299 * r + 0.587 * g + 0.114 * b;
    expect(luma, `cand-sym luma must be ≥ 150 — got ${luma.toFixed(1)} for color: ${color}`).toBeGreaterThanOrEqual(150);
  });
}
