/**
 * column_resize.spec.js — user-adjustable column widths on every grid.
 *
 * One case per backend: ag-Grid (Pulse positions), a CSS subgrid
 * (derivatives Legs) and a <table> (audit log). Each drags a header edge,
 * checks the width survives a data refresh that changes values and a page
 * reload, then resets. All APIs are mocked.
 */
import { test, expect } from '@playwright/test';
import { loginAsAdmin } from './fixtures/auth.js';

test.setTimeout(90_000);

const SYM = 'NIFTY26JUN22000CE';
const json = (body) => ({ status: 200, contentType: 'application/json', body: JSON.stringify(body) });

/** Every API mocked; `state.ltp` drives what a refresh returns. */
async function mockApi(page, state) {
  await page.route((u) => u.pathname.startsWith('/api/'), (route) => {
    const path = new URL(route.request().url()).pathname;
    const now = new Date().toISOString();
    if (path.includes('/auth/whoami')) return route.fallback();
    if (path.includes('/quotes/stream')) {
      return route.fulfill({ status: 200, contentType: 'text/event-stream', body: 'event: heartbeat\ndata: {}\n\n' });
    }
    if (path.includes('/positions')) {
      state.fetches += 1;
      return route.fulfill(json({
        rows: [{
          tradingsymbol: SYM, symbol: SYM, exchange: 'NFO', account: 'ZG0001', source: 'live',
          quantity: 75, opening_quantity: 75, overnight_quantity: 75, day_buy_quantity: 0,
          day_sell_quantity: 0, day_sell_value: 0, average_price: 150, last_price: state.ltp,
          close_price: 145, pnl: (state.ltp - 150) * 75, day_change_val: (state.ltp - 145) * 75,
          unrealised_pnl: (state.ltp - 150) * 75, realised_pnl: 0,
        }],
        summary: [], refreshed_at: now, source: 'live', as_of: null,
      }));
    }
    if (path.includes('/holdings')) return route.fulfill(json({ rows: [], summary: [], refreshed_at: now }));
    if (path.includes('/instruments')) {
      return route.fulfill(json({ cycle_date: '2026-09-29', count: 1, items: [
        { s: SYM, e: 'NFO', t: 'CE', ls: 75, ts: 0.05, u: 'NIFTY', x: '2027-12-30', k: 22000 },
      ] }));
    }
    if (path.includes('/admin/audit')) {
      state.fetches += 1;
      return route.fulfill(json({ total: 1, rows: [{
        id: 1, actor_username: 'ops', actor_role: 'admin', action: 'config.update', category: 'config',
        method: 'PUT', path: '/x', target_type: 'setting', target_id: 'k', status_code: 200,
        summary: `value ${state.ltp}`, request_id: 'abcdef123456', client_ip: '10.0.0.1', created_at: now,
      }] }));
    }
    if (path.includes('/simulator/status')) return route.fulfill(json({ active: false }));
    if (path.includes('/watchlist')) return route.fulfill(json([]));
    return route.fulfill(json({}));
  });
}

const widthOf = async (loc) => Math.round((await loc.boundingBox()).width);
const stored = (page, id) => page.evaluate((k) => JSON.parse(localStorage.getItem(`rbq.colw.${k}`) || '{}'), id);

/** Scroll the handle to the right end of its scroller: at phone width the
 *  pinned columns cover most of it, and a handle under them is (rightly) not
 *  grabbable. */
const reveal = (loc) => loc.evaluate((el) => el.scrollIntoView({ block: 'center', inline: 'end' }));

async function drag(page, handle, dx) {
  await reveal(handle);
  const b = await handle.boundingBox();
  const x = b.x + b.width / 2;
  const y = b.y + b.height / 2;
  await page.mouse.move(x, y);
  await page.mouse.down();
  await page.mouse.move(x + dx / 2, y, { steps: 4 });
  await page.mouse.move(x + dx, y, { steps: 4 });
  await page.mouse.up();
}

/** Re-fetch through the page's own refresh control, with a changed value. */
async function refresh(page, state) {
  state.ltp += 1234;
  const before = state.fetches;
  await page.getByRole('button', { name: /^Refresh / }).first().click();
  await expect.poll(() => state.fetches).toBeGreaterThan(before);
}

async function setup(page, url) {
  const state = { ltp: 160, fetches: 0 };
  await loginAsAdmin(page);
  await mockApi(page, state);
  await page.goto(url, { waitUntil: 'domcontentloaded' });
  return state;
}

/** Shared flow for one column. `header` and `handle` are locators. */
async function exercise(page, state, { header, handle, gridId, key, sortState }) {
  await expect(header).toBeVisible({ timeout: 30_000 });
  await header.scrollIntoViewIfNeeded();
  const initial = await widthOf(header);
  const sortBefore = sortState ? await sortState() : null;

  await drag(page, handle, 60);
  const resized = await widthOf(header);
  expect(resized).toBeGreaterThanOrEqual(initial + 45);
  await expect.poll(async () => (await stored(page, gridId))[key]).toBeGreaterThanOrEqual(initial + 45);
  if (sortState) expect(await sortState()).toBe(sortBefore);

  await refresh(page, state);
  await expect.poll(() => widthOf(header)).toBe(resized);

  await page.reload({ waitUntil: 'domcontentloaded' });
  await expect(header).toBeVisible({ timeout: 30_000 });
  await expect.poll(() => widthOf(header)).toBe(resized);

  await reveal(handle);
  await handle.dblclick();
  await expect.poll(async () => (await stored(page, gridId))[key]).toBeUndefined();
  await expect.poll(() => widthOf(header)).toBeLessThan(resized - 20);
}

test('ag-Grid: Pulse positions column keeps its dragged width', async ({ page }) => {
  const state = await setup(page, '/pulse');
  const grid = page.locator('[data-colw="pulse.positions"]');
  const header = grid.locator('.ag-header-cell[col-id="ltp"]');
  await expect(grid.locator('.ag-row').first()).toBeVisible({ timeout: 30_000 });
  await exercise(page, state, {
    header, handle: header.locator('.ag-header-cell-resize'), gridId: 'pulse.positions', key: 'ltp',
    sortState: () => header.getAttribute('aria-sort'),
  });
});

test('CSS grid: derivatives Legs column keeps its dragged width', async ({ page }) => {
  const state = await setup(page, '/admin/derivatives?u=NIFTY');
  const header = page.locator('.cand-headrow [data-col="avg"]');
  await exercise(page, state, {
    header, handle: header.locator('.colw-handle'), gridId: 'derivatives.legs', key: 'avg',
    sortState: () => header.getAttribute('aria-sort'),
  });
});

test('table: audit log column keeps its dragged width', async ({ page }) => {
  const state = await setup(page, '/admin/audit');
  const header = page.locator('table[data-colw="audit"] th').nth(1);
  await exercise(page, state, {
    header, handle: header.locator('.colw-handle'), gridId: 'audit', key: 'actor',
  });
});

test('card "Default size" clears the widths of the grids inside it', async ({ page }) => {
  await setup(page, '/pulse');
  const grid = page.locator('[data-colw="pulse.positions"]');
  const header = grid.locator('.ag-header-cell[col-id="ltp"]');
  await expect(grid.locator('.ag-row').first()).toBeVisible({ timeout: 30_000 });
  const initial = await widthOf(header);
  await header.scrollIntoViewIfNeeded();
  await drag(page, header.locator('.ag-header-cell-resize'), 60);
  await expect.poll(async () => (await stored(page, 'pulse.positions')).ltp).toBeGreaterThan(initial);

  await page.getByRole('button', { name: 'Expand Positions to fullscreen' }).click();
  await page.getByRole('button', { name: /^Restore .* to default size/ }).click();
  await expect.poll(async () => (await stored(page, 'pulse.positions')).ltp).toBeUndefined();
  await expect.poll(() => widthOf(header)).toBe(initial);
});

test('touch drag resizes a hand-rolled grid and the page does not overflow @mobile-only', async ({ page }) => {
  await page.setViewportSize({ width: 320, height: 700 });
  await setup(page, '/admin/audit');
  const header = page.locator('table[data-colw="audit"] th').nth(1);
  await expect(header).toBeVisible({ timeout: 30_000 });
  const initial = await widthOf(header);
  const b = await header.locator('.colw-handle').boundingBox();
  const cdp = await page.context().newCDPSession(page);
  const at = (x) => [{ x, y: b.y + b.height / 2 }];
  await cdp.send('Input.dispatchTouchEvent', { type: 'touchStart', touchPoints: at(b.x + b.width / 2) });
  await cdp.send('Input.dispatchTouchEvent', { type: 'touchMove', touchPoints: at(b.x + b.width / 2 + 50) });
  await cdp.send('Input.dispatchTouchEvent', { type: 'touchEnd', touchPoints: [] });
  await expect.poll(() => widthOf(header)).toBeGreaterThanOrEqual(initial + 35);
  expect(await page.evaluate(() => document.documentElement.scrollWidth)).toBeLessThanOrEqual(320);
});

/** One-finger horizontal drag through CDP, starting on the middle of `loc`. */
async function touchDrag(page, loc, dx) {
  const b = await loc.boundingBox();
  const cdp = await page.context().newCDPSession(page);
  const x = b.x + b.width / 2;
  const at = (px) => [{ x: px, y: b.y + b.height / 2 }];
  await cdp.send('Input.dispatchTouchEvent', { type: 'touchStart', touchPoints: at(x) });
  for (const step of [0.25, 0.5, 0.75, 1]) {
    await cdp.send('Input.dispatchTouchEvent', { type: 'touchMove', touchPoints: at(x + dx * step) });
  }
  await cdp.send('Input.dispatchTouchEvent', { type: 'touchEnd', touchPoints: [] });
}

test('touch drag resizes an ag-Grid column @mobile-only', async ({ page }) => {
  await setup(page, '/pulse');
  const grid = page.locator('[data-colw="pulse.positions"]');
  const header = grid.locator('.ag-header-cell[col-id="ltp"]');
  await expect(grid.locator('.ag-row').first()).toBeVisible({ timeout: 30_000 });
  await header.scrollIntoViewIfNeeded();
  const initial = await widthOf(header);
  await touchDrag(page, header.locator('.ag-header-cell-resize'), 60);
  await expect.poll(() => widthOf(header)).toBeGreaterThanOrEqual(initial + 35);
  await expect.poll(async () => (await stored(page, 'pulse.positions')).ltp).toBeGreaterThan(initial);
});

test('pinned Legs columns cannot cover a 320px screen @mobile-only', async ({ page }) => {
  await page.setViewportSize({ width: 320, height: 700 });
  await page.addInitScript(() => localStorage.setItem('rbq.colw.derivatives.legs', '{"symbol":600,"acct":600}'));
  await setup(page, '/admin/derivatives?u=NIFTY');
  const head = page.locator('.cand-headrow');
  const symbol = head.locator('[data-col="symbol"]');
  const acct = head.locator('[data-col="acct"]');
  await expect(symbol).toBeVisible({ timeout: 30_000 });
  await symbol.scrollIntoViewIfNeeded();
  const scroller = page.locator('.cand-scroll');
  const view = await widthOf(scroller);
  await expect.poll(() => widthOf(symbol)).toBeLessThan(view * 0.62);
  await expect.poll(() => widthOf(acct)).toBeLessThan(view * 0.45);
  // Scroll fully right: the pinned pair stays adjacent and leaves room for data.
  await scroller.evaluate((el) => { el.scrollLeft = el.scrollWidth; });
  const v = await scroller.boundingBox();
  const s = await symbol.boundingBox();
  const a = await acct.boundingBox();
  expect(Math.abs(a.x - (s.x + s.width))).toBeLessThan(8);
  expect(v.x + v.width - (a.x + a.width)).toBeGreaterThanOrEqual(48);
  const last = await head.locator('[data-col="ev"]').boundingBox();
  expect(last.x + last.width).toBeLessThanOrEqual(v.x + v.width + 1);
});
