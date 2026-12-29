/**
 * fo_close_dte_chip.spec.js (#140, #149)
 *
 * The Chain tab expiry chip counts whole IST calendar days (#149): "1d" all of
 * the day before expiry, "expires today" on expiry day, whatever the contract's
 * close. The per-contract close (stock F&O 15:45, index 15:30, MCX DST) drives
 * the fractional figures; the payoff DTE hint here is copy-only.
 *
 * Fixed clock (page.clock.install) so DTE does not drift with wall time.
 * Every API is mocked: no live broker, instrument master or quote stream.
 *
 * Fixture: expiry Thu 2026-12-31 (IST). The browser clock sits on the day
 * before expiry (2026-12-30) or on expiry day, always IST-explicit.
 *   15:35 IST on 2026-12-30 = 2026-12-30T10:05:00Z
 *   15:20 IST on 2026-12-30 = 2026-12-30T09:50:00Z
 *   15:35 IST on 2026-12-31 = 2026-12-31T10:05:00Z
 */
import { test, expect } from '@playwright/test';
import { loginAsAdmin } from './fixtures/auth.js';
import { blockLiveTicks, mockDerivativesApi, defaultStrategy, optionRow } from './fixtures/derivMock.js';
import { mockTicketEnv } from './fixtures/ticketEnv.js';
import { chainInstrumentItems, fixtureOption } from './fixtures/chainInstruments.js';

const EXPIRY = '2026-12-31';
const STOCK_ROOT = 'RELIANCE';
const INDEX_ROOT = 'NIFTY';
const STRIKES = [1300, 1350, 1400, 1450, 1500];

const T_D_MINUS_1_1535 = '2026-12-30T10:05:00Z';
const T_D_MINUS_1_1520 = '2026-12-30T09:50:00Z';
const T_EXPIRY_1535 = '2026-12-31T10:05:00Z';

/** Deterministic master rows for one underlying, single expiry. */
function foItems(u, ls, spot, e = 'NFO') {
  const items = [{ s: `${u}26DECFUT`, e, t: 'FUT', ls, ts: 0.05, u, x: EXPIRY, k: 0 }];
  for (const k of STRIKES.map((s) => s * (spot / 1400))) {
    const kk = Math.round(k);
    items.push({ s: `${u}26DEC31${kk}CE`, e, t: 'CE', ls, ts: 0.05, u, x: EXPIRY, k: kk });
    items.push({ s: `${u}26DEC31${kk}PE`, e, t: 'PE', ls, ts: 0.05, u, x: EXPIRY, k: kk });
  }
  return items;
}

/** @param {import('@playwright/test').Page} page @param {string} u @param {number} spot */
async function mockChainFor(page, u, spot, e = 'NFO') {
  const items = foItems(u, 500, spot, e);
  await blockLiveTicks(page);
  await mockTicketEnv(page);
  await page.route('**/api/instruments**', (route) => route.fulfill({
    status: 200, contentType: 'application/json',
    body: JSON.stringify({ cycle_date: EXPIRY, count: items.length, items }),
  }));
  await page.route('**/api/options/spot**', (route) => route.fulfill({
    status: 200, contentType: 'application/json',
    body: JSON.stringify({ underlying: u, spot, spot_source: 'mock', prev_close: spot }),
  }));
  await page.route('**/api/options/chain-quotes**', (route) => route.fulfill({
    status: 200, contentType: 'application/json',
    body: JSON.stringify({
      underlying: u, expiry: EXPIRY, exchange: e,
      rows: STRIKES.map((s) => s * (spot / 1400)).map((k) => {
        const kk = Math.round(k);
        return {
          k: String(kk),
          ce_sym: `${u}26DEC31${kk}CE`, ce_ls: 500, ce_bid: 50, ce_ask: 51, ce_depth_available: true,
          pe_sym: `${u}26DEC31${kk}PE`, pe_ls: 500, pe_bid: 40, pe_ask: 41, pe_depth_available: true,
        };
      }),
    }),
  }));
}

/**
 * Open /orders on the underlying's Chain tab and return the expiry chip.
 * @param {import('@playwright/test').Page} page @param {string} u
 */
async function openChain(page, u, e = 'NFO') {
  await page.goto(`/orders?symbol=${u}26DECFUT&exchange=${e}`, { waitUntil: 'domcontentloaded' });
  const chainTab = page.getByRole('tab', { name: /Chain/i }).first();
  await expect(chainTab).toBeEnabled({ timeout: 20_000 });
  await chainTab.click();
  await expect(page.locator('.oct-root').first()).toBeVisible({ timeout: 20_000 });
  const chip = page.locator('.oct-expiry-dte');
  await expect(chip).toBeVisible({ timeout: 20_000 });
  return chip;
}

test.describe('Chain tab expiry chip follows the F&O close (#140)', () => {
  test('stock F&O contract still reads "1d" at 15:35 IST on the day before expiry (closes 15:45)', async ({ page }) => {
    await page.clock.install({ time: new Date(T_D_MINUS_1_1535) });
    await loginAsAdmin(page);
    await mockChainFor(page, STOCK_ROOT, 1400);
    const chip = await openChain(page, STOCK_ROOT);
    await expect(chip).toHaveText('1d');
    await expect(chip).toHaveClass(/oct-expiry-dte-warn/);
  });

  test('stock F&O contract reads "expires today" on expiry day at 15:35 IST (still trading to 15:45)', async ({ page }) => {
    await page.clock.install({ time: new Date(T_EXPIRY_1535) });
    await loginAsAdmin(page);
    await mockChainFor(page, STOCK_ROOT, 1400);
    const chip = await openChain(page, STOCK_ROOT);
    await expect(chip).toHaveText('expires today');
    await expect(chip).toHaveClass(/oct-expiry-dte-warn/);
  });

  test('index contract still reads "1d" at 15:20 IST on the day before expiry (closes 15:30)', async ({ page }) => {
    await page.clock.install({ time: new Date(T_D_MINUS_1_1520) });
    await loginAsAdmin(page);
    await mockChainFor(page, INDEX_ROOT, 24000);
    const chip = await openChain(page, INDEX_ROOT);
    await expect(chip).toHaveText('1d');
  });
});

test.describe('Chain tab expiry chip counts IST calendar days (#149)', () => {
  const cases = [
    { name: 'index contract after its 15:30 close on the day before expiry', at: '2026-12-30T10:05:00Z', u: INDEX_ROOT, spot: 24000, e: 'NFO', want: '1d' },
    { name: 'stock contract late evening on the day before expiry', at: '2026-12-30T16:30:00Z', u: STOCK_ROOT, spot: 1400, e: 'NFO', want: '1d' },
    { name: 'MCX contract after its 23:55 close on the day before expiry', at: '2026-12-30T18:28:00Z', u: 'CRUDEOIL', spot: 6000, e: 'MCX', want: '1d' },
    { name: 'two days before expiry, after the close', at: '2026-12-29T10:05:00Z', u: INDEX_ROOT, spot: 24000, e: 'NFO', want: '2d' },
    { name: 'just after IST midnight on expiry day', at: '2026-12-30T18:31:00Z', u: INDEX_ROOT, spot: 24000, e: 'NFO', want: 'expires today' },
  ];
  for (const c of cases) {
    test(`${c.name} reads "${c.want}"`, async ({ page }) => {
      await page.clock.install({ time: new Date(c.at) });
      await loginAsAdmin(page);
      await mockChainFor(page, c.u, c.spot, c.e);
      const chip = await openChain(page, c.u, c.e);
      await expect(chip).toHaveText(c.want);
    });
  }
});

test.describe('Payoff DTE hint states the per-contract F&O close (#140)', () => {
  test('DTE info hint names stock F&O 15:45 and index F&O 15:30', async ({ page }) => {
    await loginAsAdmin(page);
    const held = fixtureOption('NIFTY', 0, 24000, 'CE');
    await blockLiveTicks(page);
    await mockDerivativesApi(page, {
      rows: [optionRow({ symbol: held.s, account: 'ZG0790', qty: 50, avgCost: 150, ltp: 170 })],
      items: chainInstrumentItems(),
      strategy: { ...defaultStrategy(held.s, 24000), days_to_expiry: 0.4 },
    });
    await page.route('**/api/accounts**', (route) => route.fulfill({
      status: 200, contentType: 'application/json',
      body: JSON.stringify({ accounts: [{ account_id: 'ZG0790', broker_id: 'zerodha_kite', country: 'IN' }] }),
    }));
    await page.goto('/admin/derivatives?u=NIFTY', { waitUntil: 'domcontentloaded', timeout: 30_000 });
    const overlay = page.locator('.payoff-stats');
    await expect(overlay).toBeVisible({ timeout: 15_000 });
    const dteLabel = overlay.locator('.ps-k', { hasText: 'DTE' }).first();
    await dteLabel.click();
    const tip = page.locator('[role="tooltip"]').filter({ hasText: 'stock F&O 15:45' });
    await expect(tip).toContainText('index F&O and CDS 15:30');
  });
});
