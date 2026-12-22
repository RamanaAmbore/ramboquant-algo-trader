/**
 * derivatives_legs_ltp_chg_after_symbol.spec.js
 *
 * Operator request (2026-12-22): on /admin/derivatives the Legs grid shows
 * LTP and day Chg % right after the Symbol (Pulse parity). Design: the
 * existing LTP / Chg % tracks (same cells, same symbolStore-fed values and
 * flash keys) moved to the first scrolling tracks after the pinned
 * Symbol + Account, in EVERY row type (head, leg, underlying-anchor, TOTAL)
 * and both track lists. No new track, no re-derivation.
 *
 * Run: cd frontend && npx playwright test e2e/derivatives_legs_ltp_chg_after_symbol.spec.js
 */
import { test, expect } from '@playwright/test';
import { readFileSync } from 'fs';
import { fileURLToPath } from 'url';
import { dirname, join } from 'path';
import { loginAsAdmin } from './fixtures/auth.js';
import { blockLiveTicks, mockDerivativesApi, optionRow } from './fixtures/derivMock.js';

test.setTimeout(60_000);

const __dirname = dirname(fileURLToPath(import.meta.url));
const DIR = join(__dirname, '..', 'src', 'routes', '(algo)', 'admin', 'derivatives');
const SYM = 'NIFTY26DEC25000CE';

async function openLegs(page) {
  await loginAsAdmin(page);
  await blockLiveTicks(page);
  await mockDerivativesApi(page, {
    rows: [optionRow({ symbol: SYM, qty: -75, avgCost: 150, ltp: 160, extra: { close_price: 145, prev_close: 145, day_change_val: 750 } })],
  });
  await page.goto('/admin/derivatives?u=NIFTY', { waitUntil: 'domcontentloaded', timeout: 30_000 });
  await expect(page.locator('.cand-row:not(.cand-row-total)').first()).toBeVisible({ timeout: 20_000 });
}

test.describe('Derivatives Legs: LTP then Chg % right after Symbol', () => {
  test('rendered row order: symbol, account, LTP, Chg %, then Qty; header matches', async ({ page }) => {
    await openLegs(page);
    const row = page.locator('.cand-row:not(.cand-row-total)').first();
    const cells = row.locator(':scope > span');
    const sym = row.locator('.cand-sym');
    await expect(sym).toContainText('25000');
    const ltp = row.locator('.leg-ltp');
    const chg = row.locator('.cand-chg-sep');
    await expect(ltp).toHaveText(/160/);
    await expect(chg).toHaveText(/%$/);
    // DOM order: symbol cell, account, ltp, chg, then qty.
    const idx = async (loc) => cells.evaluateAll((els, t) => els.indexOf(t), await loc.elementHandle());
    const iSym = await idx(sym), iLtp = await idx(ltp), iChg = await idx(chg);
    expect(iLtp).toBe(iSym + 2); // account sits between (pinned)
    expect(iChg).toBe(iLtp + 1);
    // Geometry: left-to-right x order symbol < ltp < chg < qty cell.
    const x = async (loc) => (await loc.boundingBox()).x;
    const qty = cells.nth(iChg + 1);
    expect(await x(sym)).toBeLessThan(await x(ltp));
    expect(await x(ltp)).toBeLessThan(await x(chg));
    expect(await x(chg)).toBeLessThan(await x(qty));
    // Header cells follow the same order and align with the row cells.
    const hdr = page.locator('.cand-headrow > span');
    const texts = (await hdr.allInnerTexts()).map((t) => t.replace(/[▲▼]/g, '').trim().toUpperCase());
    const hl = texts.findIndex((t) => t === 'LTP');
    expect(texts[hl + 1]).toBe('CHG %');
    expect(texts[hl + 2]).toBe('QTY');
    expect(hl).toBe(texts.findIndex((t) => t === 'ACCT') + 1);
    const hx = async (n) => (await hdr.nth(n).boundingBox()).x;
    expect(Math.abs((await hx(hl)) - (await x(ltp)))).toBeLessThan(2);
    expect(Math.abs((await hx(hl + 1)) - (await x(chg)))).toBeLessThan(2);
    // One DOM child per track in head and TOTAL rows too.
    const nHead = await page.locator('.cand-headrow > span').count();
    const nTotal = await page.locator('.cand-row-total > span').count();
    const nRow = await cells.count();
    expect(nTotal).toBe(nHead);
    expect(nRow).toBe(nHead);
  });

  test('no horizontal page overflow', async ({ page }) => {
    await openLegs(page);
    const over = await page.evaluate(() => document.documentElement.scrollWidth - document.documentElement.clientWidth);
    expect(over).toBeLessThanOrEqual(1);
  });

  test('source: tracks ltp/chg precede qty in both lists; styling uses tokens only', () => {
    const page = readFileSync(join(DIR, '+page.svelte'), 'utf-8');
    for (const marker of ['.cand-grid {\n    display: grid;', '.cand-grid.cand-grid-no-state {']) {
      const start = page.indexOf('grid-template-columns:', page.indexOf(marker));
      const slice = page.slice(start, start + 2500);
      const a = slice.indexOf('/* account'), l = slice.indexOf('/* ltp */'), c = slice.indexOf('/* chg %'), q = slice.indexOf('/* qty */');
      expect(a).toBeGreaterThan(-1);
      expect(l).toBeGreaterThan(a);
      expect(c).toBeGreaterThan(l);
      expect(q).toBeGreaterThan(c);
    }
    const leg = readFileSync(join(DIR, 'CandidateLegRow.svelte'), 'utf-8');
    const chgRule = leg.slice(leg.indexOf('.cand-chg-sep {'), leg.indexOf('}', leg.indexOf('.cand-chg-sep {')));
    expect(chgRule).toContain('var(--slate-40)');
    expect(chgRule).not.toMatch(/#[0-9a-fA-F]{3,8}|rgba?\(/);
    // LTP cell still reads the symbolStore snapshot and the shared day-class helper.
    expect(leg).toContain('liveSnap(');
    expect(leg).toContain('ltpDayClass(_chgPct)');
  });
});
