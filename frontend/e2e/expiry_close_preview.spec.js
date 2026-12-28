/**
 * expiry_close_preview.spec.js — #146: the Exp Close tab previews the selected
 * underlying/expiry as if it expired today. API fully mocked.
 *
 * Quality dimensions: SSOT (rows are the backend plan's legs), Perf (selection
 * sent as one query), Stale (no silent empty grid), Reuse (same mock idiom as
 * expiry_close_plan_grid), UX (options + futures, reasons, errors, mobile fit).
 */
import { test, expect } from '@playwright/test';
import { loginAsAdmin } from './fixtures/auth.js';
import { mockMarketStatus } from './fixtures/marketStatus.js';

test.setTimeout(60_000);

const OPT = 'NIFTY27MAR25000PE';
const FAR_OTM = 'NIFTY27MAR20000PE';
const FUT = 'NIFTY27MARFUT';
const EXPIRY = '2027-03-30';

const leg = (o) => ({
  account: 'Z1####', underlying: 'NIFTY', option_type: 'PE', expiry: EXPIRY, lots: null,
  moneyness: 'ITM', depth_pct: 1, pair_id: null, residual_qty: 0, needs_close: false,
  reason: '', order_status: null, ...o,
});

const LEGS = [
  leg({ id: 'a', symbol: OPT, qty: -50, needs_close: true, residual_qty: -50, reason: 'Equity ITM — must close before expiry' }),
  leg({ id: 'b', symbol: FAR_OTM, qty: 50, moneyness: 'OTM', reason: 'OTM: no close needed' }),
  leg({ id: 'c', symbol: FUT, option_type: 'FUT', qty: -75, position_qty: -75, moneyness: '',
    reason: 'Future: the expiry engine does not close futures. Check by hand.' }),
];

async function _mock(page, plan, { byExpiry, extra = [] } = {}) {
  const seen = [];
  const json = (body) => ({ status: 200, contentType: 'application/json', body: JSON.stringify(body) });
  const rows = { rows: [], summary: [], refreshed_at: new Date().toISOString(), source: 'snapshot', as_of: null };
  await page.route('**/api/expiry/close-plan**', (r) => {
    seen.push(new URL(r.request().url()).searchParams);
    if (!plan) return r.fulfill({ status: 500, contentType: 'application/json', body: '{"detail":"boom"}' });
    return r.fulfill(json(byExpiry ? byExpiry(seen.at(-1).get('expiry')) : plan));
  });
  await page.route('**/api/positions**', (r) => r.fulfill(json({ ...rows, rows: [{
    tradingsymbol: OPT, symbol: OPT, exchange: 'NFO', quantity: -50, opening_quantity: -50,
    overnight_quantity: -50, average_price: 200, last_price: 210, close_price: 195, pnl: -500,
    day_change_val: -50, account: 'ZG0790', source: 'live', leg_key: 'a' },
    ...extra.map((x) => ({ tradingsymbol: x.symbol, symbol: x.symbol, exchange: 'NFO', quantity: -50,
      average_price: 100, last_price: 100, close_price: 100, pnl: 0, account: 'ZG0790', source: 'live',
      leg_key: 'n' }))] })));
  await page.route('**/api/instruments**', (r) => r.fulfill(json({ cycle_date: '2027-03-01', count: 1,
    items: [{ symbol: OPT, expiry: EXPIRY }, ...extra].map((x) => (
      { s: x.symbol, e: 'NFO', t: 'PE', ls: 50, ts: 0.05, u: 'NIFTY', x: x.expiry, k: 25000 })) })));
  await page.route('**/api/holdings**', (r) => r.fulfill(json(rows)));
  await page.route('**/api/watchlist**', (r) => r.fulfill(json({ watchlists: [], symbols: [] })));
  await page.route('**/api/simulator/status**', (r) => r.fulfill(json({ active: false })));
  await page.route('**/api/quotes/stream', (r) => r.fulfill({
    status: 200, contentType: 'text/event-stream', body: 'event: heartbeat\ndata: {}\n\n' }));
  return seen;
}

async function _open(page, plan, opts) {
  await loginAsAdmin(page);
  await mockMarketStatus(page);
  const seen = await _mock(page, plan, opts);
  await page.goto('/admin/derivatives?u=NIFTY', { waitUntil: 'domcontentloaded' });
  await expect(page.locator('.cand-grid')).toBeVisible({ timeout: 15_000 });
  await page.locator('#opt-legs-view').click();
  await page.getByRole('option', { name: /^Exp Close/ }).click();
  return seen;
}

const planOf = (legs) => ({ generated_at: '2027-03-01T05:00:00Z', exchanges: [
  { exchange: 'NFO', status: 'ok', note: '', pairs: [], legs }] });

test('previews options and futures of the selected underlying', async ({ page }) => {
  const seen = await _open(page, planOf(LEGS));
  const row = (band, sym) => page.locator(`.cand-row.expiry-band-${band}[data-symbol="${sym}"]`);
  await expect(row('close', OPT)).toHaveCount(1, { timeout: 10_000 });
  await expect(row('otm', FAR_OTM)).toHaveCount(1);
  await expect(row('otm', FUT)).toHaveCount(1);
  await expect(row('otm', FUT)).toHaveAttribute('data-expiry-reason', /does not close futures/);
  expect(seen.at(-1).get('underlying')).toBe('NIFTY');
  const overflow = await page.evaluate(() => document.documentElement.scrollWidth - window.innerWidth);
  expect(overflow).toBeLessThanOrEqual(2);
});

test('no positions: the empty text says why', async ({ page }) => {
  await _open(page, planOf([]));
  await expect(page.locator('.cand-empty')).toContainText(
    'No open option or future positions in NIFTY', { timeout: 10_000 });
});

test('a load error is shown, not an empty grid', async ({ page }) => {
  await _open(page, null);
  await expect(page.locator('.cand-plan-notice[data-plan-status="unavailable"]'))
    .toContainText('failed to load', { timeout: 10_000 });
  await expect(page.locator('.cand-empty')).toContainText('did not load');
});

test('picking an expiry asks for that expiry and the rows follow', async ({ page }) => {
  const NEXT = 'NIFTY27APR25000PE';
  const all = [LEGS[0], leg({ id: 'n', symbol: NEXT, qty: -50, needs_close: true, reason: 'ITM', expiry: '2027-04-27' })];
  const seen = await _open(page, planOf(all), {
    byExpiry: (e) => planOf(e ? all.filter(l => l.expiry === e) : all),
    extra: [{ symbol: NEXT, expiry: '2027-04-27' }],
  });
  const rows = page.locator('.cand-row[data-expiry-reason]');
  await expect(rows).toHaveCount(2, { timeout: 10_000 });
  await page.locator('#opt-exp').click();
  await page.getByRole('option', { name: EXPIRY }).click();
  await expect(rows).toHaveCount(1);
  await expect(page.locator(`.cand-row[data-symbol="${OPT}"]`)).toHaveCount(1);
  expect(seen.at(-1).get('expiry')).toBe(EXPIRY);
});
