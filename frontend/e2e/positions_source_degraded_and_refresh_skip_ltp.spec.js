/**
 * NavStrip audit R1 + D1 (2026-12-16), mocked APIs only, no networkidle.
 *
 * R1 — `PositionsResponse.source`: a `snapshot-fallback` / `stale-live` frame is a
 *      masked failure. NavStrip shows it amber (`.ps-strip.ps-stale`, STALE@ title)
 *      and the response is NEVER persisted to the Tier-2 (localStorage) cache; a
 *      normal closed-hours `snapshot` is not degraded and a `live` read is persisted.
 * D1 — derivatives page Refresh, all markets closed: the positions request carries
 *      `skip_ltp=1` (snapshot path — no broker call) alongside `fresh=1`.
 *
 * Run:
 *   PLAYWRIGHT_SKIP_WEBSERVER=1 PLAYWRIGHT_BASE_URL=http://localhost:5191 \
 *   npx playwright test e2e/positions_source_degraded_and_refresh_skip_ltp.spec.js \
 *     --project=chromium-desktop --project=mobile-portrait --workers=1
 */
import { test, expect } from '@playwright/test';
import { loginAsAdmin } from './fixtures/auth.js';

const TIMEOUT = 20_000;
const OPEN = { nse_open: true, mcx_open: true, any_open: true, is_holiday: false };
const CLOSED = { nse_open: false, mcx_open: false, any_open: false, is_holiday: false };

const ROW = { account: 'ZG0790', tradingsymbol: 'GOLDM26DEC124000CE', exchange: 'MCX', product: 'NRML',
  quantity: -150, average_price: 2500, last_price: 2299, prev_close: 3974.5, overnight_quantity: 0,
  day_sell_quantity: 150, day_sell_value: 375000, prev_settlement_pnl: null, pnl: 30150, realised: 0,
  unrealised: 30150, day_change_val: 30150, underlying_ltp: null };

async function install(page, { source, asOf = null, market = OPEN, onPositions } = {}) {
  await page.route(/\/api\/market\/status\/?(\?.*)?$/, (r) =>
    r.fulfill({ status: 200, contentType: 'application/json', body: JSON.stringify(market) }));
  await page.route(/\/api\/quote\/batch\/?(\?.*)?$/, (r) =>
    r.fulfill({ status: 200, contentType: 'application/json',
      body: JSON.stringify({ refreshed_at: new Date().toISOString(), as_of: null, items: [] }) }));
  await page.route(/\/api\/positions\/?(\?.*)?$/, (r) => {
    onPositions?.(r.request().url());
    r.fulfill({ status: 200, contentType: 'application/json',
      body: JSON.stringify({ rows: [ROW], summary: [], refreshed_at: new Date().toISOString(),
        as_of: asOf, source, stale_accounts: [] }) });
  });
  for (const p of ['holdings', 'funds']) {
    await page.route(new RegExp(`\\/api\\/${p}\\/?(\\?.*)?$`), (r) =>
      r.fulfill({ status: 200, contentType: 'application/json',
        body: JSON.stringify({ rows: [], summary: [], refreshed_at: new Date().toISOString(), stale_accounts: [] }) }));
  }
}

const strip = (page) => page.locator('.ps-strip').first();
const tier2 = (page) => page.evaluate(() => {
  try { return Object.keys(localStorage).filter((k) => k.startsWith('rbq.cache.') && k.includes('positions')); }
  catch { return []; }
});

async function load(page, opts, path = '/dashboard') {
  // Weekday-session wall clock: closed-session price blanking reads Date.now(), so the pills only
  // carry a value inside a session (Thu 2026-12-17 10:30 IST). Timers still run; only Date is fixed.
  await page.clock.setFixedTime(new Date('2026-12-17T05:00:00Z'));
  await loginAsAdmin(page);
  await install(page, opts);
  const polled = page.waitForResponse(/\/api\/positions\/?(\?.*)?$/, { timeout: TIMEOUT });
  await page.goto(path, { waitUntil: 'domcontentloaded' });
  await polled;
  await expect(strip(page)).toBeVisible({ timeout: TIMEOUT });
  // Ingestion barrier: a degraded frame is awaited by its own ps-stale assertion; every other frame
  // must paint a real value before the caller asserts a NEGATIVE (not amber / not persisted).
  if (!['snapshot-fallback', 'stale-live'].includes(opts?.source)) {
    await expect(strip(page).locator('.ps-agg-v').first()).not.toHaveText(/^(—|)$/, { timeout: TIMEOUT });
  }
}

test.describe('R1: response source drives the degraded state and the Tier-2 write', () => {
  test.setTimeout(60_000);

  for (const src of ['snapshot-fallback', 'stale-live']) {
    test(`${src}: amber on NavStrip, not persisted to Tier-2`, async ({ page }) => {
      await load(page, { source: src, asOf: '2026-12-16T10:00:00+00:00' });
      await expect(strip(page)).toHaveClass(/ps-stale/);
      await expect(strip(page)).toHaveAttribute('title', /STALE@/);
      expect(await tier2(page), 'a degraded frame must never reach localStorage').toEqual([]);
    });
  }

  test('a normal snapshot (closed hours) is NOT degraded', async ({ page }) => {
    await load(page, { source: 'snapshot', asOf: '2026-12-16T10:00:00+00:00', market: CLOSED });
    await expect(strip(page)).not.toHaveClass(/ps-stale/);
  });

  test('a live read is persisted to Tier-2 and not amber', async ({ page }) => {
    await load(page, { source: 'live' });
    await expect(strip(page)).not.toHaveClass(/ps-stale/);
    await expect.poll(async () => (await tier2(page)).length, { timeout: TIMEOUT }).toBeGreaterThan(0);
  });
});

test.describe('D1: derivatives Refresh with every market closed asks for the snapshot path', () => {
  test.setTimeout(60_000);

  test('positions request carries skip_ltp=1 and fresh=1', async ({ page }) => {
    /** @type {string[]} */
    const urls = [];
    await load(page, { source: 'snapshot', asOf: '2026-12-16T10:00:00+00:00', market: CLOSED,
      onPositions: (u) => urls.push(u) }, '/admin/derivatives');
    urls.length = 0;
    const btn = page.locator('.rf-btn').first();
    await expect(btn).toBeVisible({ timeout: TIMEOUT });
    await btn.click();
    await expect.poll(() => urls.some((u) => u.includes('skip_ltp=1') && u.includes('fresh=1')),
      { timeout: TIMEOUT, message: `positions requests after Refresh: ${urls.join(' | ')}` }).toBe(true);
  });
});
