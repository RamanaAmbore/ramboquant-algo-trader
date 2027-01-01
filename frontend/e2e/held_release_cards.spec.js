/**
 * Held orders must always be releasable (#170): Release / Cancel on the HELD order card and in
 * the card window, and the Held orders box stays uncovered with the order book full screen.
 * Every /api/orders call is mocked; account ids and symbols are fake.
 */
import { test, expect } from '@playwright/test';
import { loginAsAdmin } from './fixtures/auth.js';
import { mockMarketStatus } from './fixtures/marketStatus.js';

const mkRow = (i) => ({
  id: i, account: 'ZZ0001', symbol: `GOLDM26DEC12${i}000PE`, exchange: 'MCX', transaction_type: 'BUY',
  quantity: 30, initial_price: null, status: 'HELD', engine: 'live', mode: 'live', broker_order_id: '',
  hold_json: '{"category":"expiry_close","reason":"expiry close"}', detail: 'Held: expiry close',
  created_at: new Date().toISOString(),
});

/** @param {import('@playwright/test').Page} page @param {{ refuse?: string, heldDown?: boolean, repeat?: boolean, path?: string, chases?: boolean }} [opts] */
async function open(page, { refuse, heldDown, repeat, path = '/orders', chases } = {}) {
  let chasePolls = 0;
  const rows = [1, 2, 3, 4, 5].map(mkRow);
  const posts = /** @type {string[]} */ ([]);
  await loginAsAdmin(page);
  await mockMarketStatus(page);
  await page.route('**/api/orders/**', async (route) => {
    const req = route.request();
    const url = req.url();
    const json = (body, status = 200) => route.fulfill({ status, contentType: 'application/json', body: JSON.stringify(body) });
    if (req.method() === 'POST') {
      const m = url.match(/\/orders\/held\/(\d+)\/(release|cancel)/);
      if (!m) return json({ detail: 'unexpected write' }, 400);
      posts.push(`${m[2]} ${m[1]}${url.includes('confirm_repeat=true') ? ' confirmed' : ''}`);
      if (repeat && !url.includes('confirm_repeat=true')) {
        return json({ detail: 'Confirm before placing.', extra: { needs_confirmation: ['repeat'],
          lines: ['Repeat order: BUY X already has qty 30 still open.'] } }, 409);
      }
      if (refuse) return json({ detail: refuse }, 409);
      const row = rows.find((r) => r.id === Number(m[1]));
      if (row) Object.assign(row, { status: m[2] === 'release' ? 'OPEN' : 'CANCELLED', hold_json: null });
      return json({ ok: true, status: row?.status, reason: 'ok' });
    }
    if (url.includes('/orders/held')) {
      if (heldDown) return json({ detail: 'boom' }, 500);
      return json({ held: rows.filter((r) => r.status === 'HELD').map((r) => ({
        id: r.id, account: r.account, symbol: r.symbol, exchange: r.exchange, side: 'BUY',
        qty: r.quantity, product: 'NRML', hold: r.hold_json, status: 'HELD', auto_release_at: null,
      })) });
    }
    if (chases && url.includes('/orders/chases/active')) {
      // Working on the first poll, then gone: the card shows it as a Held ghost.
      return json(chasePolls++ ? [] : [{ ...rows[0], status: 'OPEN' }]);
    }
    if (url.includes('/orders/algo/recent')) return json(rows);
    if (url.includes('/events')) return json([]);
    if (/\/api\/orders\/?(\?.*)?$/.test(url)) return json({ rows: [], refreshed_at: new Date().toISOString() });
    return json({});
  });
  await page.goto(path);
  if (path === '/orders') await expect(page.locator('.oc-book-grid .order-card')).toHaveCount(5);
  return posts;
}

const card = (page, i) => page.locator('.oc-book-grid .order-card', { hasText: `12${i}000` });
const confirmDialog = (page) => page.getByRole('dialog', { name: 'Confirm action' });

/** True when the element's centre is the top-most thing at that point (not covered or clipped). */
async function uncovered(locator) {
  await locator.scrollIntoViewIfNeeded();
  return locator.evaluate((el) => {
    const b = el.getBoundingClientRect();
    return el.contains(document.elementFromPoint(b.x + b.width / 2, b.y + b.height / 2));
  });
}

test.describe('held orders are releasable', () => {
  test('HELD card: Release asks first, then releases that order and both views drop it', async ({ page }) => {
    const posts = await open(page);
    await card(page, 2).getByRole('button', { name: 'Release' }).click();
    await expect(confirmDialog(page)).toContainText('GOLDM26DEC122000PE');
    expect(posts).toEqual([]);
    await confirmDialog(page).getByRole('button', { name: 'Release' }).click();
    await expect.poll(() => posts).toEqual(['release 2']);
    await expect(page.locator('.held-row')).toHaveCount(4);
    await expect(card(page, 2)).toHaveCount(0); // left the Held list
    await expect(page.locator('.otd-drawer')).toHaveCount(0); // the button did not open the card window
  });

  test('HELD card: Keep held sends nothing; Cancel cancels', async ({ page }) => {
    const posts = await open(page);
    await card(page, 3).getByRole('button', { name: 'Release' }).click();
    await confirmDialog(page).getByRole('button', { name: 'Keep held' }).click();
    await expect(confirmDialog(page)).toHaveCount(0);
    expect(posts).toEqual([]);
    await card(page, 3).getByRole('button', { name: 'Cancel' }).click();
    await confirmDialog(page).getByRole('button', { name: 'Cancel order' }).click();
    await expect.poll(() => posts).toEqual(['cancel 3']);
    await expect(page.locator('.held-row')).toHaveCount(4);
  });

  test('a refused release shows the backend reason and keeps the row', async ({ page }) => {
    const posts = await open(page, { refuse: 'position changed: net 0, expected <= -30 (short)' });
    await card(page, 1).getByRole('button', { name: 'Release' }).click();
    await confirmDialog(page).getByRole('button', { name: 'Release' }).click();
    await expect.poll(() => posts).toEqual(['release 1']);
    await expect(page.getByText('position changed: net 0').first()).toBeVisible();
    await expect(card(page, 1)).toHaveCount(1);
  });

  test('a failed Held orders load says so, and the card still releases', async ({ page }) => {
    const posts = await open(page, { heldDown: true });
    await expect(page.locator('.held-load-error')).toBeVisible();
    await card(page, 2).getByRole('button', { name: 'Release' }).click();
    await confirmDialog(page).getByRole('button', { name: 'Release' }).click();
    await expect.poll(() => posts).toEqual(['release 2']);
  });

  test('card window offers Release and Cancel', async ({ page }) => {
    const posts = await open(page);
    await card(page, 4).locator('.log-chip', { hasText: 'ex:' }).click();
    const drawer = page.locator('.otd-drawer');
    await expect(drawer.getByRole('button', { name: 'Cancel', exact: true })).toBeVisible();
    await drawer.getByRole('button', { name: 'Release' }).click();
    await confirmDialog(page).getByRole('button', { name: 'Release' }).click();
    await expect.poll(() => posts).toEqual(['release 4']);
    await expect(drawer).toHaveCount(0);
  });

  test('Held orders box and card buttons stay usable in and after full screen', async ({ page }) => {
    const posts = await open(page);
    const heldRelease = page.locator('.held-card .held-release').first();
    // The list keeps a readable height under the Held orders box (it was squeezed to a few px).
    expect((await page.locator('.ob-scroll').boundingBox())?.height).toBeGreaterThan(200);
    expect(await uncovered(heldRelease)).toBe(true);

    await page.locator('.ob-root').getByRole('button', { name: /full ?screen/i }).click();
    await expect(page.locator('.oc-fill')).toHaveClass(/fs-card-on/);
    expect(await uncovered(heldRelease)).toBe(true);
    expect(await uncovered(card(page, 5).getByRole('button', { name: 'Release' }))).toBe(true);
    await card(page, 5).getByRole('button', { name: 'Release' }).click();
    await confirmDialog(page).getByRole('button', { name: 'Release' }).click();
    await expect.poll(() => posts).toEqual(['release 5']);

    await page.locator('.ob-root').getByRole('button', { name: /default size/i }).click();
    await expect(page.locator('.oc-fill')).not.toHaveClass(/fs-card-on/);
    expect(await uncovered(heldRelease)).toBe(true);
  });

  test('a repeat order is placed only after the second confirmation (fat finger)', async ({ page }) => {
    const posts = await open(page, { repeat: true });
    const dialog = page.getByRole('dialog').filter({ hasText: 'already has qty 30 still open' });
    await card(page, 1).getByRole('button', { name: 'Release' }).click();
    await confirmDialog(page).getByRole('button', { name: 'Release' }).click();
    await dialog.getByRole('button', { name: 'Do not place' }).click();
    await expect(dialog).toHaveCount(0);
    expect(posts).toEqual(['release 1']);
    await expect(card(page, 1)).toHaveCount(1);
    await card(page, 1).getByRole('button', { name: 'Release' }).click();
    await confirmDialog(page).getByRole('button', { name: 'Release' }).click();
    await dialog.getByRole('button', { name: 'Place order' }).click();
    await expect.poll(() => posts).toEqual(['release 1', 'release 1', 'release 1 confirmed']);
    await expect(card(page, 1)).toHaveCount(0);
  });

  test('activity log Orders tab lists every held order with Release', async ({ page }) => {
    const posts = await open(page, { path: '/activity' });
    await page.getByRole('tab', { name: 'Orders', exact: true }).click();
    const held = page.getByRole('group', { name: 'Held orders' });
    await expect(held.getByRole('button', { name: 'Release' })).toHaveCount(5);
    await expect(held.locator('.held-rows-row').first()).toContainText('· Held');
    await held.getByRole('button', { name: 'Release' }).first().click();
    await confirmDialog(page).getByRole('button', { name: 'Release' }).click();
    await expect.poll(() => posts.length).toBe(1);
    await expect(held.getByRole('button', { name: 'Release' })).toHaveCount(4);
  });

  test('a chase that ended held keeps a Release button on its pill', async ({ page }) => {
    const posts = await open(page, { chases: true });
    const ghost = page.locator('.cc-ghost-row');
    await expect(ghost).toContainText('Held', { timeout: 20_000 });
    await ghost.getByRole('button', { name: 'Release' }).click();
    await confirmDialog(page).getByRole('button', { name: 'Release' }).click();
    await expect.poll(() => posts).toEqual(['release 1']);
  });
});

