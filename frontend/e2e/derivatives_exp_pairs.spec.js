/**
 * derivatives_exp_pairs.spec.js — issue 179: Paired and Exp Close show open
 * positions only, paired and netted as the server close plan netted them
 * (future included), with Covered and To close lots, under bucket headings
 * (To close / Netted / OTM / Futures / Not known) with C and N labels. API mocked.
 *
 * Book: 20 lots short deep put, 3 lots short further put, 12 lots short
 * near-money call, 9 lots short future (fixtures/expiryPairBook.js).
 *
 * Quality dimensions: SSOT (numbers are the plan's), Perf (one page load per
 * test), Stale (no old band/status text), Reuse (shared pair-book fixture),
 * UX (column count per row type, close ticket quantity, mobile fit). Runs on
 * the desktop and both mobile projects.
 */
import { test, expect } from '@playwright/test';
import { loginAsAdmin } from './fixtures/auth.js';
import { mockMarketStatus } from './fixtures/marketStatus.js';
import {
  PAIR_LEGS, PAIR_ACCOUNT, pairPlan, pairKey, DEEP_PUT, FURTHER_PUT, NEAR_CALL, FUTURE,
} from './fixtures/expiryPairBook.js';

test.setTimeout(60_000);

const CLOSED = 'CRUDEOIL26DEC6000PE';
const EXPECTED = { [DEEP_PUT]: ['6', '14'], [FURTHER_PUT]: ['3', '0'], [FUTURE]: ['9', '0'], [NEAR_CALL]: ['0', '12'] };

async function open(page, { plan = pairPlan(), extraBook = [], expiryBy = {} } = {}) {
  const json = (body) => ({ status: 200, contentType: 'application/json', body: JSON.stringify(body) });
  const envelope = (rows) => ({ rows, summary: [], refreshed_at: new Date().toISOString(), source: 'snapshot', as_of: null });
  await loginAsAdmin(page);
  // Before the book's 2026-12-29 expiry, so nothing reads as expired.
  await page.clock.setFixedTime(new Date('2026-12-26T11:00:00+05:30'));
  await mockMarketStatus(page);
  await page.route('**/api/expiry/close-plan**', (r) => r.fulfill(json(plan)));
  // The four open legs plus one closed position, which neither view lists.
  const book = [...PAIR_LEGS.map((l) => ({ symbol: l.symbol, qty: l.qty, key: l.leg_key })), ...extraBook,
    { symbol: CLOSED, qty: 0, key: 'closed' }];
  await page.route('**/api/positions**', (r) => r.fulfill(json(envelope(book.map((l) => ({
    tradingsymbol: l.symbol, symbol: l.symbol, exchange: 'MCX', product: 'NRML', account: PAIR_ACCOUNT,
    quantity: l.qty, lots: l.qty / 100, lot_size: 100, opening_quantity: l.qty, overnight_quantity: l.qty,
    average_price: 200, last_price: 210, close_price: 195, pnl: -500, day_change_val: -50, source: 'live',
    leg_key: l.key,
  }))))));
  await page.route('**/api/instruments**', (r) => r.fulfill(json({ cycle_date: '2026-12-26', count: 5,
    items: book.map((l) => ({ s: l.symbol, e: 'MCX', ls: 100, ts: 0.05, u: 'CRUDEOIL', x: expiryBy[l.symbol] || '2026-12-29',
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

    test('no old band header, status or St column', async ({ page }) => {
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

const OTM_PUT = 'CRUDEOIL26DEC5000PE';
const LONE_FUT = 'CRUDEOIL27JANFUT';
const UNKNOWN_CALL = 'CRUDEOIL26DEC7000CE';
const OUTSIDE = 'CRUDEOIL26DEC7100CE';
const planLeg = (symbol, o) => ({ ...PAIR_LEGS[0], id: `ZG####|MCX|${symbol}|NRML`,
  leg_key: `ZG####|MCX|${symbol}|NRML`, symbol, pair_id: null, residual_qty: 0, needs_close: false, ...o });
const MORE = [
  planLeg(OTM_PUT, { option_type: 'PE', qty: -100, lots: -1, moneyness: 'OTM', reason_code: 'OTM' }),
  planLeg(LONE_FUT, { option_type: 'FUT', qty: 100, lots: 1, position_qty: 100, moneyness: '', reason_code: 'future' }),
  planLeg(UNKNOWN_CALL, { qty: -100, lots: -1, moneyness: 'UNKNOWN', reason_code: 'UNKNOWN' }),
];
const extraBook = MORE.map((l) => ({ symbol: l.symbol, qty: l.qty, key: l.leg_key }));

/** Headings and position rows of the grid, in screen order. */
const sequence = (page) => page.locator('.cand-grid [data-bucket], .cand-grid .cand-row[data-symbol]')
  .evaluateAll((els) => els.map((e) => e.getAttribute('data-bucket') ?? e.getAttribute('data-symbol')));
const labels = (page, sym) => row(page, sym).locator('.pair-label').allTextContents();

for (const [name, pattern] of /** @type {const} */ ([['Paired', /^Paired/], ['Exp Close', /^Exp Close/]])) {
  test.describe(`${name} view buckets and labels`, () => {
    test('headings per pair group, C on rows to close, N on every netted leg', async ({ page }) => {
      await open(page, { plan: pairPlan([...PAIR_LEGS, ...MORE]), extraBook });
      await view(page, pattern);
      await expect(legRows(page)).toHaveCount(7, { timeout: 15_000 });
      const seq = await sequence(page);
      expect(seq.filter((s) => !s.startsWith('CRUDEOIL'))).toEqual(['close', 'otm', 'fut', 'unknown']);
      for (const [head, sym] of [['otm', OTM_PUT], ['fut', LONE_FUT], ['unknown', UNKNOWN_CALL]]) {
        expect(seq[seq.indexOf(head) + 1]).toBe(sym);
      }
      for (const [bucket, label, count, hint] of [
        ['close', 'To close', '4', 'action required before expiry'],
        ['otm', 'OTM', '1', 'no close needed — monitor only'],
        ['fut', 'Futures', '1', 'no paired option'],
        ['unknown', 'Not known', '1', 'not classified'],
      ]) {
        const head = page.locator(`.bucket-head[data-bucket="${bucket}"]`);
        await expect(head.locator('.bucket-head-label')).toHaveText(label);
        await expect(head.locator('.bucket-head-count')).toHaveText(count);
        await expect(head.locator('.bucket-head-hint')).toContainText(hint);
      }
      // The partly netted put has both; the netted put and the future only N.
      expect((await labels(page, DEEP_PUT)).map((t) => t[0])).toEqual(['C', 'N']);
      expect(await labels(page, FURTHER_PUT)).toEqual(['N1']);
      expect(await labels(page, FUTURE)).toEqual(['N1']);
      expect((await labels(page, NEAR_CALL)).map((t) => t[0])).toEqual(['C']);
      for (const sym of [OTM_PUT, LONE_FUT, UNKNOWN_CALL]) expect(await labels(page, sym)).toEqual([]);
      const overflow = await page.evaluate(() => document.documentElement.scrollWidth - window.innerWidth);
      expect(overflow).toBeLessThanOrEqual(2);
    });

    test('a stale pair is Not known, never OTM, and has no labels', async ({ page }) => {
      const legs = PAIR_LEGS.map((l) => (l.symbol === FUTURE ? { ...l, qty: -500, position_qty: -500, lots: -5 } : l));
      await open(page, { plan: pairPlan(legs) });
      await view(page, pattern);
      await expect(legRows(page)).toHaveCount(4, { timeout: 15_000 });
      const seq = await sequence(page);
      expect(seq.slice(0, 3)).toEqual(['close', NEAR_CALL, 'unknown']);
      expect(seq).not.toContain('otm');
      for (const sym of [DEEP_PUT, FURTHER_PUT, FUTURE]) expect(await labels(page, sym)).toEqual([]);
    });
  });
}

for (const [name, pattern] of /** @type {const} */ ([['Paired', /^Paired/], ['Exp Close', /^Exp Close/]])) {
  test(`${name}: headings and C/N labels explain themselves on click, without opening a ticket`, async ({ page }) => {
    await open(page);
    await view(page, pattern);
    await expect(legRows(page)).toHaveCount(4, { timeout: 15_000 });
    const popup = page.locator('[role="tooltip"], [role="dialog"]').filter({ visible: true });
    for (const [button, text] of /** @type {const} */ ([
      [page.locator('.bucket-head[data-bucket="close"] .bucket-head-label'), 'Unhedged ITM commodity position'],
      [row(page, DEEP_PUT).getByRole('button', { name: /What does C\d mean/ }), 'need manual close action'],
      [row(page, FURTHER_PUT).getByRole('button', { name: 'What does N1 mean?' }), 'netted against its paired opposite leg. Netted: the broker settles'],
    ])) {
      await button.click();
      await expect(popup.filter({ hasText: text })).toHaveCount(1);
      await expect(page.locator('.ot-lots-input')).toHaveCount(0);
      await page.keyboard.press('Escape');
      await expect(popup.filter({ hasText: text })).toHaveCount(0);
    }
  });
}

test('Paired puts a position outside the plan under Not known', async ({ page }) => {
  await open(page, { extraBook: [{ symbol: OUTSIDE, qty: -100, key: `ZG####|MCX|${OUTSIDE}|NRML` }] });
  await view(page, /^Paired/);
  await expect(legRows(page)).toHaveCount(5, { timeout: 15_000 });
  expect((await sequence(page)).slice(-2)).toEqual(['unknown', OUTSIDE]);
  expect(await labels(page, OUTSIDE)).toEqual([]);
});

// #175 / #178: the pair columns resize and fill full screen like every other column.
for (const [name, pattern] of /** @type {const} */ ([['Paired', /^Paired/], ['Exp Close', /^Exp Close/]])) {
  test.describe(`${name} view columns`, () => {
    const left = (loc) => loc.evaluate((el) => el.getBoundingClientRect().x + el.closest('.cand-grid').parentElement.scrollLeft);
    const width = async (loc) => Math.round((await loc.boundingBox()).width);
    const hdr = (page, key) => page.locator(`.cand-headrow [data-col="${key}"]`);

    /** Header, a body row and TOTAL share the column's left edge and width. */
    async function aligned(page, key, cls) {
      // TOTAL sums To close only; its Covered track is the cell just before it.
      const total = key === 'toClose' ? page.locator(`.cand-row-total ${cls}`)
        : page.locator('.cand-row-total .cand-to-close').locator('xpath=preceding-sibling::*[1]');
      for (const cell of [row(page, DEEP_PUT).locator(cls), total]) {
        await expect.poll(async () => Math.abs((await width(cell)) - (await width(hdr(page, key))))).toBeLessThanOrEqual(1);
        await expect.poll(async () => Math.abs((await left(cell)) - (await left(hdr(page, key))))).toBeLessThanOrEqual(1);
      }
    }

    // Mouse drag; touch resize is covered by column_resize.spec.js.
    test('Covered and To close drag to a new width that survives a reload @desktop-only', async ({ page }) => {
      await open(page);
      await view(page, pattern);
      await expect(legRows(page)).toHaveCount(4, { timeout: 15_000 });
      const saved = {};
      for (const [key, cls] of [['covered', '.cand-covered'], ['toClose', '.cand-to-close']]) {
        const handle = hdr(page, key).locator('.colw-handle');
        await handle.evaluate((el) => el.scrollIntoView({ block: 'center', inline: 'end' }));
        const before = await width(hdr(page, key));
        const b = await handle.boundingBox();
        await page.mouse.move(b.x + b.width / 2, b.y + b.height / 2);
        await page.mouse.down();
        await page.mouse.move(b.x + b.width / 2 + 60, b.y + b.height / 2, { steps: 6 });
        await page.mouse.up();
        await expect.poll(() => width(hdr(page, key))).toBeGreaterThanOrEqual(before + 55);
        saved[key] = await width(hdr(page, key));
        await aligned(page, key, cls);
      }
      await page.reload({ waitUntil: 'domcontentloaded' });
      await expect(page.locator('.cand-grid')).toBeVisible({ timeout: 20_000 });
      await view(page, pattern);
      await expect(legRows(page)).toHaveCount(4, { timeout: 15_000 });
      for (const [key, cls] of [['covered', '.cand-covered'], ['toClose', '.cand-to-close']]) {
        await expect.poll(async () => Math.abs((await width(hdr(page, key))) - saved[key])).toBeLessThanOrEqual(1);
        await aligned(page, key, cls);
      }
    });

    test('full screen fills with the pair columns aligned', async ({ page, isMobile }) => {
      await open(page);
      await view(page, pattern);
      await expect(legRows(page)).toHaveCount(4, { timeout: 15_000 });
      const rowH = async () => Math.round((await row(page, DEEP_PUT).boundingBox()).height);
      const before = await rowH();
      const card = page.locator('.opt-legs-card').first();
      await card.locator('[aria-label*="fullscreen" i]').first().click();
      await expect(page.locator('.opt-legs-card.fs-card-on')).toBeVisible();
      const gap = () => page.evaluate(() => {
        const c = document.querySelector('.opt-legs-card.fs-card-on');
        return c.getBoundingClientRect().bottom - c.querySelector('.cand-row-total').getBoundingClientRect().bottom;
      });
      if (!isMobile) {
        // Rows keep their height in full screen (#188); the grid still fills the card.
        await expect.poll(rowH).toBe(before);
        await expect.poll(gap).toBeLessThanOrEqual(24);
      }
      await aligned(page, 'covered', '.cand-covered');
      await aligned(page, 'toClose', '.cand-to-close');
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

// #177: the server plan leaves a closed contract out; Paired must not list it
// again from the broker book as "Not known".
const CLOSED_FUT = 'CRUDEOIL26NOVFUT';
const CLOSED_PUT = 'CRUDEOIL26NOV5500PE';

test('a closed contract the broker book still holds is in neither Paired nor Exp Close; Legs keeps it', async ({ page }) => {
  // Friday expiry seen on Saturday: closed, but inside the freeze window.
  const held = [CLOSED_FUT, CLOSED_PUT, LONE_FUT].map((symbol) => ({ symbol, qty: -100, key: pairKey(symbol) }));
  await open(page, {
    plan: pairPlan([...PAIR_LEGS, MORE[1]]),
    extraBook: held,
    expiryBy: { [CLOSED_FUT]: '2026-12-25', [CLOSED_PUT]: '2026-12-25', [LONE_FUT]: '2027-01-19' },
  });
  await expect(row(page, CLOSED_FUT)).toHaveCount(1, { timeout: 15_000 });
  await expect(row(page, CLOSED_PUT)).toHaveCount(1);
  for (const pattern of [/^Paired/, /^Exp Close/]) {
    await view(page, pattern);
    await expect(legRows(page)).toHaveCount(5, { timeout: 15_000 });
    await expect(row(page, LONE_FUT)).toHaveCount(1);
    await expect(row(page, CLOSED_FUT)).toHaveCount(0);
    await expect(row(page, CLOSED_PUT)).toHaveCount(0);
  }
  await page.locator('#opt-legs-view').click();
  await expect(page.getByRole('option', { name: /^Paired/ })).toHaveText(/\(5\)/);
});
