/**
 * board_symbol_ssot.spec.js (#95, #81, #93, #82)
 *
 * The screens read one shared source for index spot names, symbol parsing and
 * exchange defaults. Every API is mocked.
 *
 * Quality dimensions: SSOT (one index map feeds the picker), perf (no live
 * calls), stale code (covered by the vitest source guards), reusable fixtures,
 * UX (the watchlist row lands on the exchange the operator expects).
 */
import { test, expect } from '@playwright/test';
import { loginAsAdmin } from './fixtures/auth.js';
import { mockWatchlistApi, mockEmptyBooks } from './fixtures/watchlistMock.js';
import { mockInstrumentMaster } from './fixtures/instrumentMaster.js';
import { mockChartPageEnv } from './fixtures/chartPageEnv.js';
import { mockPulseEnv, PULSE_BOOK } from './fixtures/pulseEnv.js';

const inDays = (n) => new Date(Date.now() + n * 86_400_000)
  .toLocaleDateString('en-CA', { timeZone: 'Asia/Kolkata' });

// Bare index roots are filtered out of the typeahead, so the picker is reached
// through a stock; index names are covered by lib/__tests__/data/indexMapSsot.
test('pulse option picker spot add keeps a stock on NSE', async ({ page }) => {
  const X = inDays(30);
  await loginAsAdmin(page);
  await mockEmptyBooks(page);
  await mockInstrumentMaster(page, { items: [
    { s: 'RELIANCE', e: 'NSE', t: 'EQ', ls: 1, ts: 0.05, u: 'RELIANCE', x: '', k: 0 },
    { s: 'RELIANCE30DEC3000CE', e: 'NFO', t: 'CE', ls: 500, ts: 0.05, u: 'RELIANCE', x: X, k: 3000 },
  ] });
  await mockWatchlistApi(page);
  await page.goto('/pulse', { waitUntil: 'domcontentloaded' });
  const add = page.locator('button.mp-add-btn, [aria-label="Add to watchlist"]').first();
  await expect(add).toBeVisible({ timeout: 20_000 });
  await add.click();
  const modal = page.locator('[role="dialog"][aria-label="Add to Pulse"]');
  await expect(modal).toBeVisible();

  await modal.locator('[aria-label="Watchlist"]').click();
  await page.getByRole('option', { name: '+ New watchlist' }).click();
  await modal.locator('input[placeholder="New watchlist name"]').fill('e2e-ssot');

  const input = modal.locator('input[placeholder*="Symbol"]').first();
  const row = modal.locator('.ssi-drop .ssi-row').first();
  await expect(async () => {
    await input.fill('');
    await input.pressSequentially('RELIANCE', { delay: 40 });
    await expect(row).toBeVisible({ timeout: 2000 });
  }).toPass({ timeout: 30_000 });
  await row.click();

  const picker = page.locator('[aria-label="Pick option strike"]');
  await expect(picker).toBeVisible({ timeout: 10_000 });
  const posted = page.waitForRequest((r) =>
    r.method() === 'POST' && /\/api\/watchlist\/\d+\/items$/.test(new URL(r.url()).pathname));
  await picker.locator('[title="Add the underlying NSE equity"]').click();
  expect((await posted).postDataJSON()).toMatchObject({ tradingsymbol: 'RELIANCE', exchange: 'NSE' });
});

test('chart on an index spot name asks for that name on NSE', async ({ page }) => {
  await mockChartPageEnv(page);
  const asked = page.waitForRequest((r) => /\/api\/options\/historical/.test(r.url())
    && new URL(r.url()).searchParams.get('symbol') === 'NIFTY BANK', { timeout: 60_000 });
  await page.goto('/charts?symbol=NIFTY%20BANK', { waitUntil: 'domcontentloaded' });
  expect(new URL((await asked).url()).searchParams.get('exchange')).toBe('NSE');
});

// #81: plain equities (including '&' names and names ending in CE) are told
// apart from contracts by the shared classifier.
for (const sym of ['M&M', 'RELIANCE']) {
  test(`chart on equity ${sym} asks NSE`, async ({ page }) => {
    await mockChartPageEnv(page);
    const asked = page.waitForRequest((r) => /\/api\/options\/historical/.test(r.url())
      && new URL(r.url()).searchParams.get('symbol') === sym, { timeout: 60_000 });
    await page.goto(`/charts?symbol=${encodeURIComponent(sym)}`, { waitUntil: 'domcontentloaded' });
    expect(new URL((await asked).url()).searchParams.get('exchange')).toBe('NSE');
  });
}

// #82: a book row that carries no exchange is still quoted as F&O.
test('pulse quotes a position row without an exchange on NFO', async ({ page }) => {
  const sym = 'NIFTY99DECFUT';
  const row = { ...PULSE_BOOK[1], tradingsymbol: sym, symbol: sym, exchange: '' };
  const keys = new Set();
  await loginAsAdmin(page);
  await mockPulseEnv(page, { rows: [row], onBatch: (k) => k.forEach((x) => keys.add(x)) });
  await page.goto('/pulse', { waitUntil: 'domcontentloaded' });
  await expect.poll(() => [...keys].filter((k) => k.endsWith(`:${sym}`)), { timeout: 30_000 })
    .toContain(`NFO:${sym}`);
});
