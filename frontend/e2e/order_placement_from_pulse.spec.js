/**
 * Order placement from /pulse — end-to-end paper-mode submission.
 *
 * /pulse hosts the MarketPulse component. Order entry on this page
 * is driven by a row click → openTicket() → OrderTicket modal.
 * Alternative path: right-click a row → context menu → "Open ticket".
 *
 * Hybrid approach (same as paper_order_placement.spec.js):
 *   1. UI anchor — load /pulse, verify the MarketPulse grid mounts
 *      (.ag-theme-algo container is the cheapest marker). Catches
 *      regressions where the page entry vanishes.
 *   2. Backend chain — POST /api/orders/ticket with mode='paper'
 *      against a position-relevant NIFTY option (matching what a
 *      real /pulse row submission would do). Assert new
 *      AlgoOrder(mode='paper') row.
 *
 * Why not full UI drive? Driving an ag-grid row click is brittle
 * (virtual scrolling, dynamic data hydration). The anchor catches
 * the page-level affordance; the backend chain proves the order
 * pipeline.
 */

import { test, expect } from '@playwright/test';
import { loginAsAdmin } from './fixtures/auth.js';

const _AUTH_USER = process.env.PLAYWRIGHT_USER || 'rambo';
const _AUTH_PASS = process.env.PLAYWRIGHT_PASS || 'admin1234';
let _cachedAuth = null;

async function authOnce(page) {
  if (!_cachedAuth) {
    const envToken = process.env.PLAYWRIGHT_AUTH_TOKEN;
    let tok = envToken || null;
    if (!tok) {
      for (const delay of [0, 20000, 65000]) {
        if (delay) await new Promise((r) => setTimeout(r, delay));
        const resp = await page.request.post('/api/auth/login', {
          data: { username: _AUTH_USER, password: _AUTH_PASS },
        });
        if (resp.ok()) { tok = (await resp.json()).access_token; break; }
        if (resp.status() !== 429) throw new Error(`authOnce: /api/auth/login ${resp.status()}`);
      }
    }
    if (!tok) throw new Error('authOnce: login rate-limited');
    _cachedAuth = { token: tok, user_id: _AUTH_USER };
  }
  const { token, user_id } = _cachedAuth;
  await page.goto('/');
  await page.evaluate(({ tok, usr }) => {
    sessionStorage.setItem('ramboq_token', tok);
    sessionStorage.setItem('ramboq_user', JSON.stringify({
      user_id: usr, username: usr, role: 'admin', display_name: usr,
    }));
  }, { tok: token, usr: user_id });
  await page.context().setExtraHTTPHeaders({ Authorization: `Bearer ${token}` });
}

// Pick a NIFTY CE option to place. Reads /api/instruments which
// returns {items:[{s, e, t, ls, u, …}]} with abbreviated fields.
async function pickNiftyOption(page) {
  const r = await page.request.get('/api/instruments');
  if (!r.ok()) return null;
  const inst = await r.json();
  const items = inst.items || [];
  const ces = items.filter((x) => x.t === 'CE' && x.u === 'NIFTY');
  if (!ces.length) return null;
  const mid = ces[Math.floor(ces.length / 2)];
  return {
    tradingsymbol: mid.s,
    exchange:      mid.e || 'NFO',
    lot_size:      mid.ls || 50,
  };
}

test.describe.configure({ mode: 'serial' });
test.setTimeout(120_000);

test.describe('Order placement from /pulse', () => {

  test('1: /pulse page mounts with MarketPulse grid', async ({ page }) => {
    await authOnce(page);
    await page.goto('/pulse');
    await page.waitForLoadState('domcontentloaded');

    // ag-theme-algo container is the visible marker for the
    // MarketPulse grid mounting. It renders for both positions
    // and holdings views.
    const grid = page.locator('.ag-theme-algo').first();
    await expect(grid).toBeVisible({ timeout: 12_000 });
    console.log('[order_placement_from_pulse] /pulse grid mounted');
  });

  // The previous version POSTed a real paper order to the shared dev backend
  // as the logged-in admin. RBAC (backend/api/rbac.py CAPS['place_order'] =
  // {designated, trader}) deliberately keeps `admin` OUT of order placement,
  // so that chain can only run with a designated/trader login that this suite
  // does not (and should not) hold. It is split into two deterministic checks.

  test('2a: the ticket opened from /pulse submits a paper-mode BUY with the right payload (ticket endpoint mocked)', async ({ page }) => {
    await loginAsAdmin(page);
    /** @type {any[]} */
    const bodies = [];
    await page.route('**/api/orders/ticket', async (route) => {
      bodies.push(route.request().postDataJSON());
      await route.fulfill({ status: 200, contentType: 'application/json', body: JSON.stringify({ status: 'ok', order_id: 1, mode: 'paper' }) });
    });
    await page.route('**/api/admin/execution/mode*', (route) => route.fulfill({
      status: 200, contentType: 'application/json',
      body: JSON.stringify({ mode: 'paper', paper_trading_mode: true, dev_active: true, allowed_modes: ['paper'] }),
    }));
    await page.route('**/api/quote/?*', (route) => route.fulfill({
      status: 200, contentType: 'application/json',
      body: JSON.stringify({
        ltp: 100, bid: 99.9, ask: 100.1,
        depth_buy: [{ price: 99.9, quantity: 10, orders: 1 }],
        depth_sell: [{ price: 100.1, quantity: 10, orders: 1 }],
        ohlc: { close: 99 },
      }),
    }));
    // The ticket refuses to submit until the instrument row (lot size) resolves
    // ("Lot size unresolved"): serve a minimal instrument master so this never
    // races the real ~8 MB download.
    await page.route('**/api/instruments**', (route) => route.fulfill({
      status: 200, contentType: 'application/json',
      body: JSON.stringify({
        cycle_date: '2026-12-15', count: 1,
        items: [{ s: 'RELIANCE', e: 'NSE', t: 'EQ', ls: 1, ts: 0.05, u: 'RELIANCE', x: null }],
      }),
    }));
    await page.goto('/pulse', { waitUntil: 'domcontentloaded' });
    await expect(page.locator('.ag-theme-algo').first()).toBeVisible({ timeout: 20_000 });
    await page.waitForFunction(() => !!window.__stores?.openOrderTicketModal, null, { timeout: 30_000 });
    await page.evaluate(() => window.__stores.openOrderTicketModal({ symbol: 'RELIANCE', exchange: 'NSE', side: 'BUY', qty: 1 }));

    const submit = page.locator('.oes-common-submit').first();
    await expect(submit).toBeEnabled({ timeout: 20_000 });
    // ready = depth landed (title flips off "Waiting for market depth") and the
    // LIMIT price was auto-filled from it.
    await expect(submit).toHaveAttribute('title', 'Place the order', { timeout: 20_000 });
    await submit.click();
    await expect.poll(() => bodies.length, { timeout: 15_000 }).toBe(1);
    const b = bodies[0];
    expect(b.mode).toBe('paper');
    expect(b.side).toBe('BUY');
    expect(b.tradingsymbol).toBe('RELIANCE');
    expect(b.exchange).toBe('NSE');
    expect(b.quantity).toBe(1);
  });

  test('2b: an admin session is refused by the real backend with the place_order capability error (no order is created)', async ({ page }) => {
    await authOnce(page);
    const r = await page.request.post('/api/orders/ticket', {
      data: {
        mode: 'paper', side: 'BUY', tradingsymbol: 'RELIANCE', exchange: 'NSE',
        product: 'CNC', order_type: 'LIMIT', variety: 'regular',
        quantity: 1, price: 1.0, trigger_price: null, account: 'ZG0790',
      },
    });
    expect(r.status()).toBe(403);
    expect(await r.text()).toContain("Capability 'place_order' required");
  });
});
