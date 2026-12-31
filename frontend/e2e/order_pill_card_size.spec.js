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

/* Real row shapes: algo rows (basket with no detail, ticket with a note,
   partial, cancelled, rejected, open, held) and broker rows (no note, no mode). */
const algoBase = { account: 'ZG0000001', exchange: 'MCX', symbol: 'GOLDM27FEBFUT', transaction_type: 'BUY', quantity: 30,
  initial_price: 124360, attempts: 0, engine: 'live', mode: 'live', detail: null, agent_origin: 'manual',
  filled_quantity: 0, child_order_ids: [], created_at: '2026-09-30T03:35:00Z' };
const TICKET = '[LIVE-TICKET] manual BUY 30 GOLDM27FEBFUT @₹124360.0';
const ALGO_ROWS = [
  { ...algoBase, id: 1, status: 'FILLED', source: 'basket', agent_id: null, exchange: 'NFO', symbol: 'NIFTY26DEC25000CE',
    quantity: 75, initial_price: 150, fill_price: 151.5, filled_quantity: 75, basket_tag: 'ramboq-basket-4f1c2a9e-77b1-4a0e-9d3c-1b2a3c4d5e6f' },
  { ...algoBase, id: 2, status: 'FILLED', broker_order_id: 'B2', fill_price: 124549, filled_quantity: 30, attempts: 3, detail: TICKET },
  { ...algoBase, id: 3, status: 'OPEN', attempts: 2, current_limit: 124549, filled_quantity: 30, detail: 'PARTIAL 30/30 @ ₹124,549.00 (chasing residual 0)' },
  { ...algoBase, id: 4, status: 'CANCELLED', detail: `${TICKET} · killed by operator` },
  { ...algoBase, id: 5, status: 'REJECTED', detail: 'Insufficient funds: the required margin is not available in this account for this order.' },
  { ...algoBase, id: 6, status: 'OPEN', attempts: 1, current_limit: 124400 },
  { ...algoBase, id: 7, status: 'HELD', source: 'basket', hold_json: held.hold_json },
  { ...algoBase, id: 8, status: 'OPEN', attempts: 4, quantity: 30, filled_quantity: 10, current_limit: 124600, detail: 'PARTIAL 10/30 @ ₹124,549.00 (chasing residual 20)' },
  { ...algoBase, id: 9, status: 'FILLED', fill_price: 124360, filled_quantity: 30, target_pct: 0.3, parent_order_id: 1234567, child_order_ids: [7654321] },
];
const brokerRow = (order_id, status, extra) => ({ order_id, account: 'ZG0000001', exchange: 'MCX', tradingsymbol: 'GOLDM27FEBFUT',
  transaction_type: 'SELL', quantity: 30, filled_quantity: 0, price: 124360, average_price: 0, status, order_type: 'LIMIT',
  product: 'NRML', variety: 'regular', validity: 'DAY', order_timestamp: '2026-09-30 09:05:00', ...extra });
const BROKER_ROWS = [
  brokerRow('B2', 'COMPLETE', { average_price: 124549, filled_quantity: 30 }),
  brokerRow('B8', 'COMPLETE', { average_price: 124360, filled_quantity: 30, tag: 'ramboq-ticket' }),
  brokerRow('B9', 'OPEN'),
  brokerRow('B10', 'CANCELLED'),
  brokerRow('B11', 'REJECTED', { status_message: 'RMS:Margin Exceeds, Required:125000.00, Available:2000.00' }),
  brokerRow('B12', 'TRIGGER PENDING', { trigger_price: 124000, order_type: 'SL' }),
];

/** Measures every card of every status chip. Cards are not stretched by the grid. */
async function measureShapes(page) {
  await loginAsAdmin(page);
  await mockPulseEnv(page);
  await page.clock.setFixedTime(new Date('2026-09-30T04:30:00Z'));
  await page.route('**/api/orders/**', (route) => {
    const url = route.request().url();
    const json = (body) => route.fulfill({ status: 200, contentType: 'application/json', body: JSON.stringify(body) });
    if (url.includes('/orders/gtts')) return json({ gtts: [], count: 0 });
    if (url.includes('/orders/algo/recent')) return json(ALGO_ROWS);
    if (/\/api\/orders\/?(\?.*)?$/.test(url)) return json({ rows: BROKER_ROWS });
    return json([]);
  });
  await page.goto('/orders', { waitUntil: 'domcontentloaded' });
  await expect(page.locator('.ob-status-bar')).toBeVisible({ timeout: 30_000 });
  await page.addStyleTag({ content: '.oc-book-grid { align-items: start !important; }' });
  const all = [];
  for (const label of ['Pending/Attn', 'Open', 'Filled', 'Rejected/Cancelled']) {
    await chip(page, label).click();
    await expect(cards(page).first()).toBeVisible();
    all.push(...await cards(page).evaluateAll((els) => els.map((el) => {
      const box = (n) => n.getBoundingClientRect();
      const shown = (n) => box(n).width > 0 && box(n).height > 0 && (n.textContent || n.getAttribute('aria-label') || '').trim() !== '';
      const lines = [...el.querySelectorAll('.oc-chips .oc-row, .oc-actions-slot')];
      const outside = [...el.querySelectorAll('.log-chip, .mode-pill, button')]
        .filter((n) => box(n).top < box(el).top || box(n).bottom > box(el).bottom + 0.5);
      const foot = el.querySelector('.oc-foot');
      // Quantity and price are readable without swiping; a longer row fades at
      // its edge and its last chip can be scrolled fully into view.
      const rows = [...el.querySelectorAll('.oc-chips .oc-row')];
      const key = [...rows[0].children].filter((c) => /^(qty:|partial:|price:)/i.test(c.textContent.trim()));
      const hidden = key.filter((c) => box(c).right > box(rows[0]).right - 14 + 0.5).length + (key.length === 2 ? 0 : 1);
      const unreachable = rows.filter((r) => {
        r.scrollLeft = r.scrollWidth;
        const cut = r.lastElementChild && box(r.lastElementChild).right > box(r).right - 14 + 0.5;
        r.scrollLeft = 0;
        return cut || getComputedStyle(r).maskImage === 'none';
      }).length;
      const note = foot?.querySelector('.oc-note');
      const noteHidden = note ? box(note).top >= box(foot).bottom - 4 : false;
      return { h: box(el).height, lines: lines.length, empty: lines.filter((l) => ![...l.querySelectorAll('*')].some(shown)).length,
        outside: outside.length, hidden, unreachable, noteHidden, foot: foot?.textContent ?? '', title: foot?.getAttribute('title') ?? '',
        buttons: [...el.querySelectorAll('button')].map((b) => box(b).height) };
    })));
  }
  return all;
}

async function expectCompactCards(page) {
  const got = await measureShapes(page);
  const label = JSON.stringify(got);
  expect(got.length, label).toBe(14);
  expect(spread(got.map((g) => g.h)), label).toBeLessThanOrEqual(1);
  expect(Math.max(...got.map((g) => g.h)), label).toBeLessThanOrEqual(108);
  expect(got.filter((g) => g.lines !== 3 || g.empty || g.outside || g.hidden || g.unreachable || g.noteHidden), label).toEqual([]);
  expect(got.filter((g) => !g.foot.includes('time:')), label).toEqual([]);
  expect(Math.min(...got.flatMap((g) => g.buttons)), label).toBeGreaterThanOrEqual(27);
  for (const text of [TICKET, 'killed by operator', 'Insufficient funds', 'RMS:Margin Exceeds', 'chasing residual 0']) {
    expect(got.some((g) => g.title.includes(text)), `${text} is in a note tooltip`).toBe(true);
  }
}

test.describe('compact order cards with no blank line', () => {
  test('every row shape has one height and no empty line', async ({ page }) => {
    await expectCompactCards(page);
  });

  for (const width of [1024, 640]) {
    test(`narrow multi-column cards at ${width}px @desktop-only`, async ({ page }) => {
      await page.setViewportSize({ width, height: 900 });
      await expectCompactCards(page);
    });
  }
});
