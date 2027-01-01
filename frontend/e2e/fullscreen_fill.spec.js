/**
 * Every full-screen surface fills the available width and height, at three
 * viewport sizes, and leaving full screen restores the previous size.
 * The shared mechanism is `.fs-card-on` + `.fs-fill` / `.fs-pass` in app.css.
 * All API traffic is mocked.
 */
import { test, expect } from '@playwright/test';
import { readFileSync } from 'node:fs';
import { loginAsAdmin, loginAsRole } from './fixtures/auth.js';
import { mockMarketStatus } from './fixtures/marketStatus.js';
import { mockPulseEnv } from './fixtures/pulseEnv.js';
import { mockPulseSurface } from './fixtures/pulseSurface.js';
import { mockDerivativesApi, blockLiveTicks, optionRow, defaultStrategy } from './fixtures/derivMock.js';
import { mockTwoAccountOrders, ACTIVITY_NOW_ISO } from './fixtures/activityAccountsMock.js';
import { mockSimApi } from './fixtures/simApi.js';
import { mockChartApis, mockChartShell } from './fixtures/chartMocks.js';

const SIZES = [[1700, 1000], [1280, 720], [375, 812]];
const CYCLE = JSON.parse(readFileSync(new URL('./fixtures/marketCycle.json', import.meta.url), 'utf8'));
const json = (body) => (route) => route.fulfill({ status: 200, contentType: 'application/json', body: JSON.stringify(body) });

async function login(page, role) {
  if (role) await loginAsRole(page, role);
  else await loginAsAdmin(page);
  await page.addInitScript(() => sessionStorage.setItem('ramboq_user',
    JSON.stringify({ username: 'rambo', role: 'admin', display_name: 'E2E' })));
}

// ── page setups ──────────────────────────────────────────────────────────────

async function pulse(page) {
  await login(page);
  await mockPulseEnv(page);
  // Enough movers and holdings that every Pulse card offers its full-screen button.
  const movers = Array.from({ length: 60 }, (_, i) => ({ tradingsymbol: `MOV${i}`, exchange: 'NSE',
    last_price: 100 + i, previous_close: 100, change_pct: i % 2 ? 9 : -9, peak_pct: i % 2 ? 9 : -9, sticky: false }));
  await mockPulseSurface(page, { movers });
  const holdings = Array.from({ length: 40 }, (_, i) => ({ tradingsymbol: `HOLD${i}`, symbol: `HOLD${i}`,
    account: 'ZG0790', exchange: 'NSE', quantity: 10, opening_quantity: 10, average_price: 100, last_price: 110,
    close_price: 105, pnl: 100, inv_val: 1000, cur_val: 1100 }));
  await page.route('**/api/holdings**', json({ rows: holdings, summary: [], refreshed_at: new Date().toISOString(), source: 'snapshot', as_of: null }));
  await page.goto('/pulse', { waitUntil: 'domcontentloaded' });
}

async function derivatives(page) {
  await login(page);
  await blockLiveTicks(page);
  await mockMarketStatus(page);
  const sym = 'NIFTY26DEC25000CE';
  await mockDerivativesApi(page, {
    rows: [optionRow({ symbol: sym, qty: -50 }), optionRow({ symbol: 'NIFTY26DEC24000PE', qty: -50 })],
    items: [
      { s: sym, e: 'NFO', t: 'CE', ls: 25, ts: 0.05, u: 'NIFTY', x: '2030-12-31', k: 25000 },
      { s: 'NIFTY26DEC24000PE', e: 'NFO', t: 'PE', ls: 25, ts: 0.05, u: 'NIFTY', x: '2030-12-31', k: 24000 },
    ],
    strategy: defaultStrategy(sym),
  });
  await page.goto('/admin/derivatives?u=NIFTY', { waitUntil: 'domcontentloaded' });
}

async function orders(page) {
  await login(page);
  await mockMarketStatus(page);
  await blockLiveTicks(page);
  await mockTwoAccountOrders(page);
  await page.goto('/orders', { waitUntil: 'domcontentloaded' });
}

async function health(page) {
  await login(page);
  await mockMarketStatus(page);
  await page.route('**/api/admin/health', json({ branch: 'dev', broker_accounts: [], cache: { key_count: 0, keys: [] },
    db: {}, paper: {}, sim: {}, ticker: {}, persistence: { stores: {} } }));
  await page.route((url) => url.pathname.startsWith('/api/admin/market-cycle'), json(CYCLE));
  await page.goto('/admin/health', { waitUntil: 'domcontentloaded' });
}

async function mcp(page, reply) {
  await login(page, 'designated');
  await mockMarketStatus(page);
  await page.route('**/api/research/threads**', json([]));
  await page.route('**/api/research/drafts**', json([]));
  await page.route('**/api/charts/paper-status**', json({ branch: 'main' }));
  await page.route('**/api/research/chat**', json({ reply: reply || 'ok', response: reply || 'ok' }));
  await page.route('**/api/mcp/chat**', json({ reply: reply || 'ok' }));
  await page.goto('/admin/mcp', { waitUntil: 'domcontentloaded' });
}

async function mcpReply(page) {
  await mcp(page, 'A short reply.');
  await page.locator('section[aria-label="MCP chat"] textarea').fill('hello');
  await page.getByRole('button', { name: 'Send', exact: true }).click();
  await expect(page.locator('.lab-chat-reply')).toBeVisible();
}

async function sandbox(page, tab, names = ['NIFTY']) {
  await login(page);
  await mockMarketStatus(page);
  await blockLiveTicks(page);
  await mockSimApi(page);
  const chartOf = (symbol) => ({ symbol, ticks: Array.from({ length: 30 }, (_, i) => ({ ts: new Date(Date.UTC(2026, 11, 28, 4, i)).toISOString(), ltp: 25000 + i * 5 })), events: [], orders: [] });
  const charts = names.map(chartOf);
  await page.route('**/api/simulator/status**', json({ active: true, run_active: true, enabled: true,
    underlyings: Object.fromEntries(names.map((n) => [n, 25000])), positions: [], summary_positions: [], summary_holdings: [] }));
  await page.route('**/api/replay/status**', json({ active: false }));
  await page.route('**/api/replay/results**', json([]));
  await page.route('**/api/replay/orders**', json([]));
  await page.route(/\/api\/charts\/symbols/, json({ symbols: names, items: names.map((n) => ({ symbol: n, kind: 'underlying', underlying: null })) }));
  await page.route(/\/api\/charts\/(price-history\/batch|batch)/, json({ charts }));
  await page.route(/\/api\/charts\/price-history\?/, json(charts[0]));
  await page.goto(`/admin/execution?tab=${tab}`, { waitUntil: 'domcontentloaded' });
}

async function shell(page, path = '/dashboard') {
  await login(page);
  await mockChartShell(page);
  await mockChartApis(page);
  await mockTwoAccountOrders(page);
  await page.goto(path, { waitUntil: 'domcontentloaded' });
  await expect(page.locator('.page-header')).toBeVisible({ timeout: 30_000 });
  await page.waitForTimeout(1500);
}

// ── surfaces ─────────────────────────────────────────────────────────────────

const expandIn = (cardSel) => async (page) => {
  const card = page.locator(cardSel).first();
  await expect(card).toBeAttached({ timeout: 30_000 });
  const btn = card.getByRole('button', { name: /^Expand.* to fullscreen$/ }).first();
  await btn.scrollIntoViewIfNeeded({ timeout: 30_000 });
  await btn.click();
};

/** Card surface: `card` selects the card root, `parts` the content that must fill it. */
const CARDS = [
  { id: 'pulse-pinned', setup: pulse, card: '.mp-bucket-pinwatch', parts: '.bucket-grid' },
  { id: 'pulse-gainers', setup: pulse, card: '.mp-bucket-winners', parts: '.bucket-grid' },
  { id: 'pulse-losers', setup: pulse, card: '.mp-bucket-losers', parts: '.bucket-grid' },
  { id: 'pulse-positions', setup: pulse, card: '.mp-bucket-positions', parts: '.bucket-grid' },
  { id: 'pulse-holdings', setup: pulse, card: '.mp-bucket-holdings', parts: '.bucket-grid' },
  { id: 'orders-book', setup: orders, card: '.ob-root', before: '.bucket-card-activity', parts: '.ob-scroll' },
  { id: 'market-cycle', setup: health, card: '[data-testid="market-cycle-card"]', parts: '.mc-days' },
  { id: 'mcp-entry', ownSurface: true, setup: (p) => mcp(p), card: 'section[aria-label="MCP chat"]', parts: '.lab-chat-input, .lab-chat-actions' },
  { id: 'mcp-reply', ownSurface: true, setup: mcpReply, card: 'section[aria-label="MCP chat"]', parts: '.lab-chat-input, .lab-chat-reply' },
  { id: 'sim-charts', setup: (p) => sandbox(p, 'sim'), card: '.sim-card:has(.sim-charts)', parts: '.sim-charts .price-chart', tall: '.chart-svg' },
  { id: 'replay-charts', setup: (p) => sandbox(p, 'replay'), card: '.sim-card:has(.replay-charts)', parts: '.replay-charts .price-chart', tall: '.chart-svg' },
  { id: 'deriv-payoff', setup: derivatives, card: '.opt-payoff', parts: '.payoff-chart > *', tall: '.payoff-svg-stack' },
  { id: 'deriv-legs', setup: derivatives, card: '.opt-legs-card', parts: '.cand-scroll' },
  { id: 'deriv-paired', setup: derivatives, card: '.opt-legs-card', parts: '.cand-scroll', view: /^Paired/ },
  { id: 'deriv-expclose', setup: derivatives, card: '.opt-legs-card', parts: '.cand-scroll', view: /^Exp Close/ },
  { id: 'deriv-snapshot', setup: derivatives, card: '.opt-byund-card', parts: '.byund-scroll' },
];

/** Modal / sheet surfaces that occupy the whole area below the page header. */
const SHEETS = [
  { id: 'activity-orders', setup: (p) => shell(p), key: 'h', card: '.alm-panel', parts: '.lp-body-wrap > *, .alm-body .log-panel, .alm-body .lp-order-scroll' },
  { id: 'chart-modal', setup: (p) => shell(p), key: 'k', card: '.cm-modal', parts: '.cm-chart-card, .cw-chart-container' },
  { id: 'order-ticket', setup: (p) => shell(p), key: 't', card: '.canonical-modal-panel', parts: '.oes-body, .oes-bottom-panel' },
];

/** The order form keeps its height: the book below takes only the surplus. */
async function ticketFormShown(panel) {
  await expect(panel.getByRole('button', { name: 'BUY', exact: true })).toBeInViewport();
  const [shown, needed] = await panel.locator('.oes-ticket-body').evaluate((el) => [
    el.parentElement.clientHeight, el.scrollHeight]);
  const tall = panel.page().viewportSize().width > 600;
  expect(shown, 'order form height').toBeGreaterThanOrEqual(tall ? needed - 2 : 200);
}

/** Full screen card opened from inside a sheet. */
async function ticketSheet(page) {
  await shell(page);
  await page.keyboard.press('t');
  await expect(page.locator('.canonical-modal-panel').first()).toBeVisible({ timeout: 30_000 });
  await page.waitForTimeout(1500);
}
CARDS.push({ id: 'ticket-orderbook', setup: ticketSheet, card: '.canonical-modal-panel .ob-root',
  before: '.canonical-modal-panel', parts: '.ob-scroll' });

/** Gaps (px) between the card's content box and the union of the visible parts. */
function measure(card, parts) {
  return card.evaluate((el, sel) => {
    const c = el.getBoundingClientRect();
    const s = getComputedStyle(el);
    const px = (v) => parseFloat(v) || 0;
    const box = {
      left: c.left + px(s.borderLeftWidth) + px(s.paddingLeft),
      right: c.left + px(s.borderLeftWidth) + el.clientWidth - px(s.paddingRight),
      bottom: c.top + px(s.borderTopWidth) + el.clientHeight - px(s.paddingBottom),
    };
    const rects = [...el.querySelectorAll(sel)].map((n) => n.getBoundingClientRect()).filter((r) => r.width > 0 && r.height > 0);
    if (!rects.length) return { missing: true };
    const left = Math.min(...rects.map((r) => r.left));
    const right = Math.max(...rects.map((r) => r.right));
    const bottom = Math.max(...rects.map((r) => r.bottom));
    // Children squeezed below their own content with no way to scroll to it.
    const crushed = [...el.children].filter((k) => {
      const ks = getComputedStyle(k);
      return ks.display !== 'none' && ks.position !== 'absolute' && ks.position !== 'fixed'
        && ks.overflowY === 'hidden' && k.scrollHeight > k.clientHeight + 4;
    }).map((k) => k.className);
    // Width the grid columns leave unused (negative = horizontal scroll, which is fine).
    const colGaps = [...el.querySelectorAll('.ag-root-wrapper')].filter((g) => g.offsetWidth > 0).map((g) => {
      const vp = g.querySelector('.ag-body-viewport');
      const w = (q) => g.querySelector(q)?.getBoundingClientRect().width || 0;
      return Math.round((vp?.clientWidth || 0) - w('.ag-pinned-left-header') - w('.ag-header-container') - w('.ag-pinned-right-header'));
    });
    return {
      colGaps,
      gapLeft: Math.round(left - box.left), gapRight: Math.round(box.right - right),
      // Content past the fold is fine when the card scrolls.
      gapBottom: Math.round(box.bottom - el.scrollTop - bottom),
      height: Math.round(Math.max(...rects.map((r) => r.height))),
      scrolls: el.scrollHeight > el.clientHeight + 1,
      crushed,
      card: [Math.round(c.width), Math.round(c.height)],
    };
  }, parts);
}

/**
 * Tallest horizontal band of the card with nothing in it, in px. Content is
 * list and grid containers, rows, drawings, controls and text. A container that
 * fills the card counts: its rows keep their natural height.
 */
function emptyBand(card) {
  return card.evaluate((el) => {
    const c = el.getBoundingClientRect();
    const top = c.top + el.clientTop;
    const bottom = top + el.clientHeight;
    const INK = '.order-cli-err, .ag-overlay-no-rows-wrapper, .ag-row, .ag-header, tr, .log-row, .lp-conn-row, .order-card, .lab-chat-reply, .fs-rows, .cand-body-rows, .ob-scroll, .lp-order-scroll, .byund-scroll, .ag-root-wrapper, .byund-row > span, .cand-body-rows > div, .cand-body-rows > div > span, svg, canvas, img, input, textarea, select, button, [data-fs-ink]';
    const spans = [];
    for (const n of el.querySelectorAll('*')) {
      const own = n.matches(INK) || [...n.childNodes].some((t) => t.nodeType === 3 && t.textContent.trim());
      if (!own) continue;
      const r = n.getBoundingClientRect();
      const s = getComputedStyle(n);
      if (r.width < 2 || r.height < 2 || s.visibility === 'hidden' || s.opacity === '0') continue;
      // Clip to every scrolling / hidden ancestor, so off-screen rows do not count.
      let a = Math.max(r.top, top);
      let b = Math.min(r.bottom, bottom);
      for (let p = n.parentElement; p && p !== el; p = p.parentElement) {
        if (getComputedStyle(p).overflowY === 'visible') continue;
        const q = p.getBoundingClientRect();
        a = Math.max(a, q.top);
        b = Math.min(b, q.bottom);
      }
      if (b > a) spans.push([a, b, `${n.tagName.toLowerCase()}.${String(n.className?.baseVal ?? n.className).split(' ')[0]}`]);
    }
    spans.sort((x, y) => x[0] - y[0]);
    let reach = top;
    let worst = { px: 0, after: 'top', before: '' };
    let last = 'top';
    for (const [a, b, name] of [...spans, [bottom, bottom, 'bottom']]) {
      if (a - reach > worst.px) worst = { px: Math.round(a - reach), after: last, before: name };
      if (b > reach) { reach = b; last = name; }
    }
    return worst;
  });
}

/** Largest band allowed: card padding, a chip row gap, a control margin (the
 * ticket has 33px from its last depth row to the footer text: padding only). */
const BAND_MAX = 36;
const assertNoBand = (band, label) => expect(band.px,
  `${label}: empty band between ${band.after} and ${band.before}`).toBeLessThanOrEqual(BAND_MAX);

const rectOf = async (loc) => {
  const r = await loc.boundingBox();
  return r && [Math.round(r.width), Math.round(r.height)];
};

async function report(id, w, h, m) {
  if (process.env.FS_MEASURE) console.log(`FSM ${id} ${w}x${h} ${JSON.stringify(m)}`);
}

function assertFills(m, label) {
  expect(m.missing, `${label}: content not found`).toBeFalsy();
  expect(Math.abs(m.gapLeft), `${label}: left gap`).toBeLessThanOrEqual(12);
  expect(Math.abs(m.gapRight), `${label}: right gap`).toBeLessThanOrEqual(12);
  expect(m.gapBottom, `${label}: empty band below content`).toBeLessThanOrEqual(12);
  if (!m.scrolls) expect(m.gapBottom, `${label}: content past the card`).toBeGreaterThanOrEqual(-2);
  expect(m.crushed, `${label}: clipped siblings`).toEqual([]);
  for (const g of m.colGaps) expect(g, `${label}: unused grid width`).toBeLessThanOrEqual(24);
}

test.describe('full screen fills the space @desktop-only', () => {
  for (const surface of CARDS) {
    for (const [w, h] of SIZES) {
      test(`${surface.id} at ${w}x${h}`, async ({ page }) => {
        await page.setViewportSize({ width: w, height: h });
        await surface.setup(page);
        const card = page.locator(surface.card).first();
        await expect(card).toBeAttached({ timeout: 30_000 });
        if (surface.view) {
          await page.locator('#opt-legs-view').click();
          await page.getByRole('option', { name: surface.view }).click();
        }
        const beforeEl = page.locator(surface.before || surface.card).first();
        await page.waitForTimeout(1500);
        const before = await rectOf(beforeEl);
        await expandIn(surface.card)(page);
        await expect(card).toHaveClass(/fs-card-on/);
        await page.waitForTimeout(800);
        const m = await measure(card, surface.parts);
        const band = await emptyBand(card);
        await report(surface.id, w, h, { ...m, band });
        if (process.env.FS_SHOTS) await page.screenshot({ path: `${process.env.FS_SHOTS}/${surface.id}-${w}.png` });
        assertFills(m, surface.id);
        assertNoBand(band, surface.id);
        const paint = await card.evaluate((el) => [getComputedStyle(el).opacity, getComputedStyle(el).backgroundColor]);
        expect(paint[0], `${surface.id}: opacity`).toBe('1');
        if (!surface.ownSurface) expect(paint[1], `${surface.id}: opaque surface`).toMatch(/^rgb\(/);
        if (surface.tall) {
          const share = (await card.locator(surface.tall).first().boundingBox()).height / m.card[1];
          expect(share, `${surface.id}: drawing height share`).toBeGreaterThan(0.6);
        }
        await page.keyboard.press('Escape');
        await expect(card).not.toHaveClass(/fs-card-on/);
        await page.waitForTimeout(800);
        const after = await rectOf(beforeEl);
        expect(after?.[0], 'width restored').toBe(before?.[0]);
        expect(Math.abs((after?.[1] ?? 0) - (before?.[1] ?? 0)), 'height restored').toBeLessThanOrEqual(4);
      });
    }
  }

  for (const surface of SHEETS) {
    for (const [w, h] of SIZES) {
      test(`${surface.id} at ${w}x${h}`, async ({ page }) => {
        await page.setViewportSize({ width: w, height: h });
        await surface.setup(page);
        await page.keyboard.press(surface.key);
        const card = page.locator(surface.card).first();
        await expect(card).toBeVisible({ timeout: 30_000 });
        await page.waitForTimeout(2000);
        const m = await measure(card, surface.parts);
        const band = await emptyBand(card);
        await report(surface.id, w, h, { ...m, band });
        if (process.env.FS_SHOTS) await page.screenshot({ path: `${process.env.FS_SHOTS}/${surface.id}-${w}.png` });
        assertFills(m, surface.id);
        assertNoBand(band, surface.id);
        if (surface.id === 'order-ticket') await ticketFormShown(card);
      });
    }
  }
});

test.describe('orders full screen keeps held orders reachable @desktop-only', () => {
  for (const [w, h] of SIZES) {
    test(`held card and order list at ${w}x${h}`, async ({ page }) => {
      await page.setViewportSize({ width: w, height: h });
      // Registered after orders()'s **/api/orders/** mock so it wins, then reload.
      await orders(page);
      await page.route('**/api/orders/held/', json({ held: [
        { id: 1, side: 'SELL', qty: 25, symbol: 'NIFTY26DEC25000CE', account: 'ZG0790', hold: '{"category":"expiry_close"}' },
      ] }));
      await page.reload({ waitUntil: 'domcontentloaded' });
      const held = page.locator('.held-card');
      await expect(held).toBeVisible({ timeout: 30_000 });
      await expandIn('.ob-root')(page);
      await page.waitForTimeout(800);
      const release = held.getByRole('button', { name: 'Release', exact: true }).first();
      await release.scrollIntoViewIfNeeded();
      const hit = await release.evaluate((el) => {
        const r = el.getBoundingClientRect();
        return el.contains(document.elementFromPoint(r.left + r.width / 2, r.top + r.height / 2));
      });
      expect(hit, 'held order Release button is not covered').toBe(true);
      const m = await measure(page.locator('section.bucket-card-activity'), '.ob-root');
      assertFills(m, 'orders section with held rows');
    });
  }
});

/** Height of the first scrolling grid row, px. */
const rowHeight = (card) => card.locator('.ag-center-cols-container .ag-row').first()
  .evaluate((el) => Math.round(el.getBoundingClientRect().height));

/** Measure and report one state of a card; no empty band allowed. */
async function noBand(card, id, w, h) {
  const band = await emptyBand(card);
  await report(id, w, h, { band });
  if (process.env.FS_SHOTS) await card.page().screenshot({ path: `${process.env.FS_SHOTS}/${id}-${w}.png` });
  assertNoBand(band, id);
}

test.describe('full screen with little or no content @desktop-only', () => {
  const GRIDS = [
    { id: 'gainers', card: '.mp-bucket-winners' },
    { id: 'holdings', card: '.mp-bucket-holdings' },
  ];
  for (const [w, h] of SIZES) {
    for (const g of GRIDS) {
      test(`${g.id}: one row, no rows, restored at ${w}x${h}`, async ({ page }) => {
        await page.setViewportSize({ width: w, height: h });
        await pulse(page);
        const card = page.locator(g.card).first();
        await expect(card.locator('.ag-center-cols-container .ag-row').first()).toBeVisible({ timeout: 30_000 });
        // A row just mounted can still measure 0; the baseline is its laid-out height.
        await expect.poll(() => rowHeight(card), { message: 'first row laid out' }).toBeGreaterThan(20);
        const base = await rowHeight(card);
        await expandIn(g.card)(page);
        await card.getByRole('button', { name: /symbol filter$/ }).click();
        const box = card.getByRole('textbox', { name: /by symbol$/ });
        const rows = card.locator('.ag-center-cols-container .ag-row');
        // The longest symbol in view matches only itself.
        const symbols = await card.locator('.ag-pinned-left-cols-container [col-id="tradingsymbol"], [col-id="tradingsymbol"].ag-cell')
          .allInnerTexts();
        const one = symbols.map((t) => t.trim().split(/\s+/)[0]).sort((a, b) => b.length - a.length)[0];
        await box.fill(one);
        await expect(rows).toHaveCount(1);
        await expect.poll(() => rowHeight(card), { message: 'the single row keeps its height' }).toBe(base);
        await noBand(card, `${g.id}-one-row`, w, h);
        await box.fill('ZZZZ');
        await expect(rows).toHaveCount(0);
        // The grid body itself keeps the whole card.
        assertFills(await measure(card, '.bucket-grid'), `${g.id} with no rows`);
        await box.fill(one);
        await page.keyboard.press('Tab');
        await page.waitForTimeout(500);
        await card.getByRole('button', { name: /^Restore .* to default size$/ }).click();
        await expect(card).not.toHaveClass(/fs-card-on/);
        await expect.poll(() => rowHeight(card), { message: 'row height restored' }).toBe(base);
      });
    }

    test(`order book with no orders at ${w}x${h}`, async ({ page }) => {
      await page.setViewportSize({ width: w, height: h });
      await orders(page);
      await page.route(/\/api\/orders\/(algo\/recent)?(\?|$)/, json([]));
      await page.route('**/api/orders/', json({ rows: [] }));
      await page.reload({ waitUntil: 'domcontentloaded' });
      await expandIn('.ob-root')(page);
      await page.waitForTimeout(800);
      await noBand(page.locator('.ob-root').first(), 'orders-empty', w, h);
    });

    test(`every activity log tab at ${w}x${h}`, async ({ page }) => {
      await page.setViewportSize({ width: w, height: h });
      await shell(page);
      await page.keyboard.press('h');
      const panel = page.locator('.alm-panel');
      await expect(panel).toBeVisible({ timeout: 30_000 });
      const tabs = panel.getByRole('tab');
      await expect(tabs.first()).toBeVisible();
      const count = await tabs.count();
      expect(count, 'log tabs').toBeGreaterThanOrEqual(5);
      for (let i = 0; i < count; i++) {
        const name = (await tabs.nth(i).innerText()).trim().split(/\s+/)[0];
        await tabs.nth(i).click();
        await page.waitForTimeout(800);
        await noBand(panel, `log-${name}`, w, h);
      }
    });

    test(`order ticket tabs at ${w}x${h}`, async ({ page }) => {
      await page.setViewportSize({ width: w, height: h });
      await page.route('**/api/admin/grammar/tokens**', json([]));
      await ticketSheet(page);
      const panel = page.locator('.canonical-modal-panel').first();
      for (const name of ['CHART', 'CLI', 'TICKET']) {
        await panel.getByRole('tab', { name: new RegExp(`^${name}$`, 'i') }).click();
        await page.waitForTimeout(800);
        await noBand(panel, `ticket-${name}`, w, h);
      }
      await ticketFormShown(panel);
    });

    for (const tab of ['sim', 'replay']) {
      test(`${tab} with three charts shares the height at ${w}x${h}`, async ({ page }) => {
        await page.setViewportSize({ width: w, height: h });
        const names = ['BANKNIFTY', 'FINNIFTY', 'NIFTY'];
        await sandbox(page, tab, names);
        const sel = `.sim-card:has(.${tab}-charts)`;
        await expect(page.locator(`.${tab}-charts .price-chart`)).toHaveCount(3, { timeout: 30_000 });
        await expandIn(sel)(page);
        await page.waitForTimeout(800);
        const card = page.locator(sel).first();
        await noBand(card, `${tab}-three`, w, h);
        const heights = await card.locator('.price-chart').evaluateAll((els) => els.map((e) => e.getBoundingClientRect().height));
        expect(Math.max(...heights) - Math.min(...heights), 'charts share the height').toBeLessThanOrEqual(8);
      });
    }
  }
});

/** `n` open orders; the 6th has a very long symbol that wraps. */
const manyOrders = (n) => Array.from({ length: n }, (_, i) => ({
  order_id: `LONG-${i}`, status: 'OPEN', account: 'ZG0790', exchange: 'NFO',
  tradingsymbol: i === 5 ? `LONGSYM${'X'.repeat(300)}` : `RBQ-L${i}`,
  transaction_type: 'BUY', quantity: 50, filled_quantity: 0, price: 100, order_type: 'LIMIT',
  product: 'MIS', variety: 'regular', order_timestamp: ACTIVITY_NOW_ISO,
}));

/** The list scrolls to its last item, and one tall item does not inflate the rest. */
async function longList(scroller, items, id) {
  await expect.poll(() => items.count(), { message: `${id}: items` }).toBeGreaterThanOrEqual(30);
  const heightsOf = () => items.evaluateAll((els) => els.map((e) => e.getBoundingClientRect().height));
  const natural = await heightsOf();
  await items.nth(5).evaluate((el) => { el.style.minHeight = '400px'; });
  const grown = await heightsOf();
  // Items not sharing the tall one's row keep exactly their own height.
  expect(Math.abs(grown[20] - natural[20]), `${id}: a tall item does not inflate the others`).toBeLessThanOrEqual(1);
  expect(grown[20], `${id}: natural height in a full list`).toBeLessThan(200);
  await items.last().scrollIntoViewIfNeeded();
  const reachable = await items.last().evaluate((el) => {
    const r = el.getBoundingClientRect();
    return el.contains(document.elementFromPoint(r.left + Math.min(20, r.width / 2), r.bottom - 4));
  });
  expect(reachable, `${id}: last item is reachable`).toBe(true);
  expect(await scroller.evaluate((el) => el.scrollHeight > el.clientHeight), `${id}: scrolls`).toBe(true);
}

test.describe('full screen long lists scroll to the end @desktop-only', () => {
  for (const [w, h] of SIZES) {
    for (const where of ['orders', 'ticket']) {
      test(`${where} order book with 40 orders at ${w}x${h}`, async ({ page }) => {
        await page.setViewportSize({ width: w, height: h });
        const book = async () => {
          await page.route('**/api/orders/', json({ rows: manyOrders(40) }));
        };
        if (where === 'orders') {
          await orders(page);
          await book();
          await page.reload({ waitUntil: 'domcontentloaded' });
          await expandIn('.ob-root')(page);
        } else {
          await shell(page);
          await book();
          await page.reload({ waitUntil: 'domcontentloaded' });
          await expect(page.locator('.page-header')).toBeVisible({ timeout: 30_000 });
          await page.waitForTimeout(1500);
          await page.keyboard.press('t');
        }
        const root = page.locator(where === 'orders' ? '.ob-root' : '.canonical-modal-panel .ob-root').first();
        const scroller = root.locator('.ob-scroll');
        await expect(scroller).toBeVisible({ timeout: 30_000 });
        await page.waitForTimeout(1500);
        await longList(scroller, root.locator('.oc-book-grid > *'), `${where} book`);
        if (process.env.FS_SHOTS) await page.screenshot({ path: `${process.env.FS_SHOTS}/long-${where}-${w}.png` });
      });
    }

    test(`activity agents log with 80 entries at ${w}x${h}`, async ({ page }) => {
      await page.setViewportSize({ width: w, height: h });
      await shell(page);
      const events = Array.from({ length: 80 }, (_, i) => ({ id: i + 1, agent_id: 1, agent_slug: 'e2e',
        event_type: 'triggered', trigger_condition: i === 5 ? 'long words '.repeat(80) : `rule ${i}`,
        detail: null, sim_mode: false, timestamp: ACTIVITY_NOW_ISO }));
      await page.route('**/api/agents/events/recent**', json(events));
      await page.reload({ waitUntil: 'domcontentloaded' });
      await expect(page.locator('.page-header')).toBeVisible({ timeout: 30_000 });
      await page.waitForTimeout(1500);
      await page.keyboard.press('h');
      await page.locator('.alm-panel').getByRole('tab', { name: /^Agents/i }).click();
      const scroller = page.locator('.alm-panel .log-rows');
      await expect(scroller).toBeVisible({ timeout: 30_000 });
      await page.waitForTimeout(1500);
      await longList(scroller, scroller.locator('.log-row'), 'agents log');
      if (process.env.FS_SHOTS) await page.screenshot({ path: `${process.env.FS_SHOTS}/long-log-${w}.png` });
    });
  }
});

test.describe('full screen keeps leg rows their own height @desktop-only', () => {
  for (const view of [null, /^Paired/]) {
    test(`legs grid ${view ? view.source.slice(1) : 'Legs'} view`, async ({ page }) => {
      await page.setViewportSize({ width: 1700, height: 1000 });
      await derivatives(page);
      const card = page.locator('.opt-legs-card').first();
      await expect(card).toBeAttached({ timeout: 30_000 });
      if (view) {
        await page.locator('#opt-legs-view').click();
        await page.getByRole('option', { name: view }).click();
      }
      const cell = card.locator('.cand-body-rows > div > span').first();
      await expect(cell).toBeVisible({ timeout: 30_000 });
      const heightOf = () => cell.evaluate((el) => Math.round(el.parentElement.getBoundingClientRect().height
        || el.getBoundingClientRect().height));
      await page.waitForTimeout(1500);
      const natural = await heightOf();
      await expandIn('.opt-legs-card')(page);
      await expect(card).toHaveClass(/fs-card-on/);
      await expect.poll(heightOf, { message: 'leg row keeps its height' }).toBeLessThanOrEqual(natural + 2);
    });
  }
});
