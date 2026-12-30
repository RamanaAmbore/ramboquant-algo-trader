/**
 * One size for every order card and status pill, whatever the status.
 *   - /orders order book: card height, pill width/height and Modify/Cancel/
 *     Reconcile touch size across OPEN, TRIGGER PENDING, COMPLETE, REJECTED,
 *     CANCELLED, HELD, CANCEL_FAILED.
 *   - Chases card: the OPEN and trigger-pending pills and rows match.
 *   - Full screen: the list container fills the card; no card stretches.
 * Each card is measured alone in its view, so CSS grid row stretch cannot hide a
 * height difference.
 */
import { test, expect } from '@playwright/test';
import { loginAsAdmin } from './fixtures/auth.js';
import { mockPulseEnv } from './fixtures/pulseEnv.js';

const row = (i, status) => ({ order_id: `SIZE-${i}`, account: 'ZG0000001', exchange: 'NSE', tradingsymbol: 'RELIANCE',
  transaction_type: 'BUY', quantity: 10, filled_quantity: 0, price: 2500, status, order_type: 'LIMIT',
  product: 'CNC', variety: 'regular', order_timestamp: '2026-09-30 09:05:00' });
/** The extra fields real rows carry, which add chips to their card. */
const EXTRA = {
  'TRIGGER PENDING': { trigger_price: 2490 },
  COMPLETE: { average_price: 2501, filled_quantity: 10 },
  REJECTED: { status_message: 'Insufficient funds: the required margin is not available in this account for this order. Add funds and place it again.' },
};
const held = { id: 71, account: 'ZG0000001', exchange: 'NSE', symbol: 'RELIANCE', transaction_type: 'BUY', quantity: 10,
  initial_price: 2500, status: 'HELD', hold_json: JSON.stringify({ category: 'review', reason: 'review' }),
  created_at: '2026-09-30T03:35:00Z' };

/** status -> [filter chip label, has Modify/Cancel buttons] */
const STATUSES = {
  OPEN: 'Open', 'TRIGGER PENDING': 'Open', COMPLETE: 'Filled', REJECTED: 'Rejected/Cancelled',
  CANCELLED: 'Rejected/Cancelled', HELD: 'Pending/Attn', CANCEL_FAILED: 'Pending/Attn',
};

async function open(page, statuses) {
  await loginAsAdmin(page);
  await mockPulseEnv(page);
  await page.clock.setFixedTime(new Date('2026-09-30T04:30:00Z'));
  await page.route('**/api/orders/**', (route) => {
    const url = route.request().url();
    const json = (body) => route.fulfill({ status: 200, contentType: 'application/json', body: JSON.stringify(body) });
    if (url.includes('/orders/gtts')) return json({ gtts: [], count: 0 });
    if (url.includes('/orders/algo/recent')) return json(statuses.includes('HELD') ? [held] : []);
    if (/\/api\/orders\/?(\?.*)?$/.test(url)) {
      return json({ rows: statuses.filter((s) => s !== 'HELD').map((s) => ({ ...row(Object.keys(STATUSES).indexOf(s), s), ...EXTRA[s] })) });
    }
    return json([]);
  });
  await page.goto('/orders', { waitUntil: 'domcontentloaded' });
  await expect(page.locator('.ob-status-bar')).toBeVisible({ timeout: 30_000 });
}

const chip = (page, label) => page.locator('.ob-sc', { has: page.locator('.ob-sc-l', { hasText: new RegExp(`^${label}$`) }) });
const cards = (page) => page.locator('.oc-book-grid .order-card');

/** Card height, pill box and action-button boxes of the only card in view. */
async function sizeOf(page, status) {
  await open(page, [status]);
  await chip(page, STATUSES[status]).click();
  await expect(cards(page)).toHaveCount(1);
  return cards(page).first().evaluate((el) => {
    const box = (n) => { const r = n.getBoundingClientRect(); return { w: r.width, h: r.height }; };
    const pill = el.querySelector('.algo-status-pill');
    return { card: box(el).h, pill: box(pill), clipped: pill.scrollWidth > pill.clientWidth,
      buttons: [...el.querySelectorAll('button')].map(box) };
  });
}

const spread = (values) => Math.max(...values) - Math.min(...values);

for (const [width, height] of [[1400, 900], [375, 800]]) {
  test.describe(`order card and pill size at ${width}px`, () => {
    test.use({ viewport: { width, height } });

    test('every status has the same card height and pill size', async ({ page }) => {
      test.setTimeout(180_000);
      const sizes = {};
      for (const status of Object.keys(STATUSES)) {
        const p = await page.context().newPage();
        await p.setViewportSize({ width, height });
        sizes[status] = await sizeOf(p, status);
        await p.close();
      }
      const all = Object.values(sizes);
      const label = JSON.stringify(sizes);
      expect(spread(all.map((s) => s.pill.w)), label).toBeLessThanOrEqual(1);
      expect(spread(all.map((s) => s.pill.h)), label).toBeLessThanOrEqual(1);
      expect(spread(all.map((s) => s.card)), label).toBeLessThanOrEqual(1);
      expect(all.filter((s) => s.clipped), label).toEqual([]);
      const buttons = all.flatMap((s) => s.buttons);
      expect(buttons.length, label).toBeGreaterThanOrEqual(6);
      expect(Math.min(...buttons.map((b) => b.h)), label).toBeGreaterThanOrEqual(27);
    });

    test('chase rows: OPEN and trigger-pending pills and rows match', async ({ page }) => {
      await open(page, ['OPEN', 'TRIGGER PENDING']);
      const rows = page.locator('.cc-pending-row');
      await expect(rows).toHaveCount(2);
      const got = await rows.evaluateAll((els) => els.map((el) => {
        const pill = el.querySelector('.algo-status-pill');
        const r = pill.getBoundingClientRect();
        return { w: r.width, h: r.height, row: el.getBoundingClientRect().height, clipped: pill.scrollWidth > pill.clientWidth };
      }));
      const label = JSON.stringify(got);
      expect(spread(got.map((g) => g.w)), label).toBeLessThanOrEqual(1);
      expect(spread(got.map((g) => g.h)), label).toBeLessThanOrEqual(1);
      expect(spread(got.map((g) => g.row)), label).toBeLessThanOrEqual(1);
      expect(got.filter((g) => g.clipped), label).toEqual([]);
    });

    for (const [name, statuses] of [['one OPEN alone', ['OPEN']], ['one OPEN with closed orders', ['OPEN', 'COMPLETE', 'REJECTED', 'CANCELLED']]]) {
      test(`full screen with ${name}: the list fills, the cards do not grow`, async ({ page }) => {
        await open(page, statuses);
        await chip(page, 'Open').click();
        await expect(cards(page)).toHaveCount(1);
        const heightOf = () => cards(page).first().evaluate((el) => el.getBoundingClientRect().height);
        const natural = await heightOf();
        await page.locator('.ob-root').getByRole('button', { name: /^Expand.* to fullscreen$/ }).first().click();
        await expect(page.locator('.bucket-card-activity')).toHaveClass(/fs-card-on/);
        await expect.poll(async () => Math.abs((await heightOf()) - natural), { message: 'card keeps its size' }).toBeLessThanOrEqual(1);
        const gap = await page.locator('.bucket-card-activity').evaluate((el) =>
          el.getBoundingClientRect().bottom - el.querySelector('.ob-scroll').getBoundingClientRect().bottom);
        expect(gap, 'list container reaches the card bottom').toBeLessThanOrEqual(24);
        const share = await page.locator('.ob-scroll').evaluate((el) => el.getBoundingClientRect().height);
        expect(share, 'list container takes the spare height').toBeGreaterThan(height * 0.5);
      });
    }
  });
}

test.describe('the order list takes the spare height outside full screen', () => {
  for (const width of [1400, 375]) {
    test(`tall ${width}px page: section reaches the footer, the card keeps its size`, async ({ page }) => {
      await page.setViewportSize({ width, height: 1600 });
      await open(page, ['OPEN']);
      await chip(page, 'Open').click();
      await expect(cards(page)).toHaveCount(1);
      const got = await page.evaluate(() => {
        const box = (s) => document.querySelector(s).getBoundingClientRect();
        const section = box('.bucket-card-activity');
        return { toFooter: box('footer').top - section.bottom, inSection: section.bottom - box('.ob-scroll').bottom,
          list: box('.ob-scroll').height, card: box('.oc-book-grid .order-card').height };
      });
      const label = JSON.stringify(got);
      expect(got.toFooter, label).toBeLessThanOrEqual(24);
      expect(got.inSection, label).toBeLessThanOrEqual(24);
      expect(got.list, label).toBeGreaterThan(got.card * 2);
      expect(got.card, label).toBeLessThan(180);
    });
  }

  test('order-ticket sheet: one OPEN card keeps its size @desktop-only', async ({ page }) => {
    await page.setViewportSize({ width: 1400, height: 1200 });
    await open(page, ['OPEN']);
    await page.locator('.page-header').click();
    await page.keyboard.press('t');
    const card = page.locator('.canonical-modal-panel .oc-book-grid .order-card');
    await expect(card).toHaveCount(1, { timeout: 30_000 });
    expect((await card.boundingBox()).height).toBeLessThan(180);
  });
});
