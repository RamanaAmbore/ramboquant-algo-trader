/**
 * derivatives_exp_pairs.spec.js — issue 179: Paired and Exp Close show open
 * positions only, paired and netted as the server close plan netted them
 * (future included), with Covered and To close lots and no labels. API mocked.
 *
 * Book: 20 lots short deep put, 3 lots short further put, 12 lots short
 * near-money call, 9 lots short future (fixtures/expiryPairBook.js).
 *
 * Quality dimensions: SSOT (numbers are the plan's), Perf (one page load per
 * test), Stale (no band/chip/status text), Reuse (shared pair-book fixture),
 * UX (column count per row type, close ticket quantity, mobile fit). Runs on
 * the desktop and both mobile projects.
 */
import { test, expect } from '@playwright/test';
import { loginAsAdmin } from './fixtures/auth.js';
import { mockMarketStatus } from './fixtures/marketStatus.js';
import {
  PAIR_LEGS, PAIR_ACCOUNT, pairPlan, DEEP_PUT, FURTHER_PUT, NEAR_CALL, FUTURE,
} from './fixtures/expiryPairBook.js';

test.setTimeout(60_000);

const CLOSED = 'CRUDEOIL26DEC6000PE';
const EXPECTED = { [DEEP_PUT]: ['6', '14'], [FURTHER_PUT]: ['3', '0'], [FUTURE]: ['9', '0'], [NEAR_CALL]: ['0', '12'] };

async function open(page, { plan = pairPlan() } = {}) {
  const json = (body) => ({ status: 200, contentType: 'application/json', body: JSON.stringify(body) });
  const envelope = (rows) => ({ rows, summary: [], refreshed_at: new Date().toISOString(), source: 'snapshot', as_of: null });
  await loginAsAdmin(page);
  // Before the book's 2026-12-29 expiry, so nothing reads as expired.
  await page.clock.setFixedTime(new Date('2026-12-26T11:00:00+05:30'));
  await mockMarketStatus(page);
  await page.route('**/api/expiry/close-plan**', (r) => r.fulfill(json(plan)));
  // The four open legs plus one closed position, which neither view lists.
  const book = [...PAIR_LEGS.map((l) => ({ symbol: l.symbol, qty: l.qty, key: l.leg_key })),
    { symbol: CLOSED, qty: 0, key: 'closed' }];
  await page.route('**/api/positions**', (r) => r.fulfill(json(envelope(book.map((l) => ({
    tradingsymbol: l.symbol, symbol: l.symbol, exchange: 'MCX', product: 'NRML', account: PAIR_ACCOUNT,
    quantity: l.qty, lots: l.qty / 100, lot_size: 100, opening_quantity: l.qty, overnight_quantity: l.qty,
    average_price: 200, last_price: 210, close_price: 195, pnl: -500, day_change_val: -50, source: 'live',
    leg_key: l.key,
  }))))));
  await page.route('**/api/instruments**', (r) => r.fulfill(json({ cycle_date: '2026-12-26', count: 5,
    items: book.map((l) => ({ s: l.symbol, e: 'MCX', ls: 100, ts: 0.05, u: 'CRUDEOIL', x: '2026-12-29',
      t: l.symbol === FUTURE ? 'FUT' : l.symbol.slice(-2), k: Number(l.symbol.slice(-6, -2)) || 0 })) })));
  await page.route('**/api/holdings**', (r) => r.fulfill(json(envelope([]))));
  await page.route('**/api/watchlist**', (r) => r.fulfill(json({ watchlists: [], symbols: [] })));
  await page.route('**/api/simulator/status**', (r) => r.fulfill(json({ active: false })));
  await page.route('**/api/quotes/stream', (r) => r.fulfill({
    status: 200, contentType: 'text/event-stream', body: 'event: heartbeat\ndata: {}\n\n' }));
  await page.goto('/admin/derivatives?u=CRUDEOIL', { waitUntil: 'domcontentloaded' });
  await expect(page.locator('.cand-grid')).toBeVisible({ timeout: 20_000 });
}

async function view(page, name) {
  await page.locator('#opt-legs-view').click();
  await page.getByRole('option', { name }).click();
}

const legRows = (page) => page.locator('.cand-grid .cand-row:not(.cand-row-total)');
const row = (page, sym) => page.locator(`.cand-grid .cand-row[data-symbol="${sym}"]`);

/** Cells that take a grid track (the narrow-viewport decision cells do not). */
const cells = (loc) => loc.evaluate((el) => [...el.children].filter((c) => getComputedStyle(c).display !== 'none').length);

for (const [name, pattern, hasAnchor] of /** @type {const} */ ([
  ['Paired', /^Paired/, true], ['Exp Close', /^Exp Close/, false]])) {
  test.describe(`${name} view`, () => {
    test('nets the pair, future included, into covered and to close lots', async ({ page }) => {
      await open(page);
      await view(page, pattern);
      await expect(legRows(page)).toHaveCount(4, { timeout: 15_000 });
      for (const [sym, [covered, toClose]] of Object.entries(EXPECTED)) {
        await expect(row(page, sym).locator('.cand-covered')).toHaveText(covered);
        await expect(row(page, sym).locator('.cand-to-close')).toHaveText(toClose);
      }
      await expect(row(page, CLOSED)).toHaveCount(0);
      // The pair is contiguous with the future last, and shares one tint.
      const order = await legRows(page).evaluateAll((els) => els.map((e) => e.getAttribute('data-symbol')));
      const first = order.indexOf(DEEP_PUT);
      expect(order.slice(first, first + 3)).toEqual([DEEP_PUT, FURTHER_PUT, FUTURE]);
      await expect(page.locator('.cand-row[data-pair-tint="0"]')).toHaveCount(3);
      await expect(row(page, NEAR_CALL)).not.toHaveAttribute('data-pair-tint', /./);
    });

    test('no labels, chips, status or St column', async ({ page }) => {
      await open(page);
      await view(page, pattern);
      await expect(legRows(page)).toHaveCount(4, { timeout: 15_000 });
      await expect(page.locator(
        '.expiry-band-header, .expiry-id-chip, .expiry-ord, .cand-state-cell, .cand-state-hdr, .cand-split-tag, .cand-qty-split',
      )).toHaveCount(0);
      for (const text of await legRows(page).allTextContents()) {
        expect(text).not.toMatch(/netted|held|OPEN|CLOSED|unhedged|offsets/i);
      }
    });

    test('header, rows, TOTAL (and anchor) have one cell per column track', async ({ page }) => {
      await open(page);
      await view(page, pattern);
      await expect(legRows(page)).toHaveCount(4, { timeout: 15_000 });
      const decision = (page.viewportSize()?.width ?? 0) >= 1180 ? 3 : 0;
      const tracks = 25 + decision;
      await expect.poll(async () => (await page.locator('.cand-grid').evaluate(
        (el) => getComputedStyle(el).gridTemplateColumns)).trim().split(/\s+/).length).toBe(tracks);
      expect(await cells(page.locator('.cand-headrow'))).toBe(tracks);
      for (const sym of Object.keys(EXPECTED)) expect(await cells(row(page, sym))).toBe(tracks);
      const total = page.locator('.cand-row-total');
      expect(await cells(total)).toBe(tracks);
      await expect(total.locator('.cand-to-close')).toHaveText('26');
      const anchor = page.locator('.cand-row-underlying-anchor');
      await expect(anchor).toHaveCount(hasAnchor ? 1 : 0);
      if (hasAnchor) expect(await cells(anchor)).toBe(tracks);
      const overflow = await page.evaluate(() => document.documentElement.scrollWidth - window.innerWidth);
      expect(overflow).toBeLessThanOrEqual(2);
    });

    test('a plan that does not know the book shows a dash, never 0', async ({ page }) => {
      // The plan was made when the future was 5 lots: its whole pair is stale.
      const legs = PAIR_LEGS.map((l) => (l.symbol === FUTURE ? { ...l, qty: -500, position_qty: -500, lots: -5 } : l));
      await open(page, { plan: pairPlan(legs) });
      await view(page, pattern);
      await expect(legRows(page)).toHaveCount(4, { timeout: 15_000 });
      for (const sym of [DEEP_PUT, FURTHER_PUT, FUTURE]) {
        await expect(row(page, sym).locator('.cand-to-close')).toHaveText('—');
        await expect(row(page, sym).locator('.cand-covered')).toHaveText('—');
      }
      await expect(row(page, NEAR_CALL).locator('.cand-to-close')).toHaveText('12');
      await expect(page.locator('.cand-row-total .cand-to-close')).toHaveText('—');
    });
  });
}

test('Legs view has no Covered / To close columns', async ({ page }) => {
  await open(page);
  await expect(legRows(page).first()).toBeVisible({ timeout: 15_000 });
  await expect(page.locator('.cand-covered, .cand-to-close')).toHaveCount(0);
});

for (const pattern of [/^Paired/, /^Exp Close/]) {
  test(`a ${pattern.source.slice(1)} row opens a close ticket for the lots still to close`, async ({ page }) => {
    await open(page);
    await view(page, pattern);
    await expect(row(page, DEEP_PUT).locator('.cand-to-close')).toHaveText('14', { timeout: 15_000 });
    await row(page, DEEP_PUT).locator('.cand-to-close').click();
    await expect(page.locator('.ot-lots-input').first()).toHaveValue('14', { timeout: 10_000 });
  });
}
