// #187: lifetime P&L and holdings Day P&L follow the symbolStore tick, ticks add
// no requests, and nothing from the book is painted after sign-out.
import { test, expect } from '@playwright/test';
import { loginAsAdmin } from './fixtures/auth.js';
import { readFileSync } from 'fs';

const json = (route, body) => route.fulfill({ status: 200, contentType: 'application/json', body: JSON.stringify(body) });
const POS = { account: 'ZG0001', tradingsymbol: 'NIFTY26DECFUT', exchange: 'NFO', product: 'NRML', quantity: 5000,
  overnight_quantity: 5000, average_price: 80, prev_close: 90, close_price: 90, last_price: 100, pnl: 100000,
  realised: 0, unrealised: 100000, day_change_val: 50000, prev_settlement_pnl: 50000 };
const HOLD = { account: 'ZG0001', tradingsymbol: 'INFY', exchange: 'NSE', quantity: 1000, average_price: 90,
  prev_close: 100, close_price: 100, last_price: 105, pnl: 15000, day_change_val: 5000, inv_val: 90000, cur_val: 105000 };

async function mockBook(page, { login = true } = {}) {
  if (login) await loginAsAdmin(page);
  // The tick is used only while the exchange is open: a fixed weekday session time.
  await page.clock.setFixedTime(new Date('2026-12-30T05:30:00Z'));
  await page.route('**/api/market/status', (r) => json(r, { nse_open: true, mcx_open: true, any_open: true, is_holiday: false }));
  await page.route('**/api/positions**', (r) => json(r, { source: 'live', rows: [POS], refreshed_at: new Date().toISOString() }));
  await page.route('**/api/holdings**', (r) => json(r, { source: 'live', rows: [HOLD], refreshed_at: new Date().toISOString() }));
}
const tick = (page, sym, ltp) => page.evaluate(async ([s, l]) => {
  // @ts-ignore
  const store = await import('/src/lib/data/symbolStore.svelte.js');
  store.mergeSymbolUpdate(s, { ltp: l });
}, [sym, ltp]);
/** ag-Grid renders a row once per pane under one row-id: find it by symbol, read the cell by id. */
async function cell(page, sym, col) {
  const row = page.locator('.ag-row', { has: page.locator('[col-id="tradingsymbol"]', { hasText: sym }) }).first();
  await expect(row).toBeAttached({ timeout: 25_000 });
  const id = await row.getAttribute('row-id');
  return page.locator(`.ag-row[row-id="${id}"] [col-id="${col}"]`).first();
}

test('@desktop-only Performance: a tick moves lifetime 1.00L to 1.05L and holdings day 5K to 6K, with no extra book requests', async ({ page }) => {
  await mockBook(page);
  await page.goto('/performance', { waitUntil: 'domcontentloaded' });
  await expect(await cell(page, /NIFTY/, 'pnl')).toContainText('1.00L', { timeout: 25_000 });
  let calls = 0;
  page.on('request', (r) => { if (/\/api\/(positions|holdings|funds)/.test(r.url())) calls += 1; });
  await tick(page, 'NIFTY26DECFUT', 101);
  await tick(page, 'INFY', 106);
  await expect(await cell(page, /NIFTY/, 'pnl')).toContainText('1.05L');
  await page.getByRole('tab', { name: 'Holdings' }).click();
  await expect(await cell(page, 'INFY', 'day_change_val')).toContainText('6');
  for (let i = 0; i < 20; i++) await tick(page, 'INFY', 106 + (i % 2));
  await page.waitForTimeout(800);
  expect(calls, 'ticks must not trigger book fetches').toBeLessThanOrEqual(3);
});

test('@desktop-only closed exchange: a leftover tick leaves the settled figures', async ({ page }) => {
  await mockBook(page);
  await page.clock.setFixedTime(new Date('2026-12-27T06:00:00Z')); // a Sunday
  await page.route('**/api/market/status', (r) => json(r, { nse_open: false, nfo_open: false, mcx_open: false, any_open: false, is_holiday: false }));
  await page.route('**/api/holdings**', (r) => json(r, { source: 'snapshot', refreshed_at: new Date().toISOString(),
    rows: [{ ...HOLD, prev_close: 110, close_price: 110, last_price: 110, day_change_val: 500, pnl: 20000 }] }));
  await page.goto('/performance', { waitUntil: 'domcontentloaded' });
  await expect(await cell(page, /NIFTY/, 'pnl')).toContainText('1.00L', { timeout: 25_000 });
  await tick(page, 'NIFTY26DECFUT', 101);
  await tick(page, 'INFY', 109.5);
  await page.waitForTimeout(1500);
  await expect(await cell(page, /NIFTY/, 'pnl')).toContainText('1.00L');
  await page.getByRole('tab', { name: 'Holdings' }).click();
  await expect(await cell(page, 'INFY', 'day_change_val')).toHaveText('₹500');
  await expect(await cell(page, 'INFY', 'pnl')).toContainText('20K');
});

test('derivatives with a held stock: ticks add no strategy-analytics requests', async ({ page }) => {
  await mockBook(page);
  let strategyCalls = 0;
  await page.route('**/api/options/strategy-analytics**', (r) => { strategyCalls += 1; return json(r, {}); });
  await page.goto('/admin/derivatives', { waitUntil: 'domcontentloaded' });
  await page.waitForTimeout(5000);
  const before = strategyCalls;
  for (let i = 0; i < 20; i++) { await tick(page, 'INFY', 106 + (i % 2)); await page.waitForTimeout(100); }
  expect(strategyCalls - before).toBeLessThanOrEqual(1);
});

test('@desktop-only after sign-out a failing book fetch paints no rows from the signed-in session', async ({ page }) => {
  await mockBook(page, { login: false });
  // Signed in once only (the shared fixture re-injects on every load, which would undo sign-out).
  await page.addInitScript(() => {
    if (sessionStorage.getItem('e2e.seeded')) return;
    sessionStorage.setItem('e2e.seeded', '1');
    sessionStorage.setItem('ramboq_token', 'e2e-token');
    sessionStorage.setItem('ramboq_user', JSON.stringify({ username: 'rambo', role: 'admin', display_name: 'Rambo' }));
  });
  await page.route('**/api/auth/whoami', (r) => json(r, { role: 'admin', caps: [] }));
  await page.goto('/performance', { waitUntil: 'domcontentloaded' });
  await expect(await cell(page, /NIFTY/, 'pnl')).toBeVisible({ timeout: 25_000 });
  await page.unroute('**/api/positions**');
  await page.unroute('**/api/holdings**');
  await page.route('**/api/positions**', (r) => r.abort());
  await page.route('**/api/holdings**', (r) => r.abort());
  const signOut = page.getByRole('button', { name: 'Sign Out' }).first();
  await signOut.click();
  await page.waitForURL(/\/about/);
  await page.locator('a[href="/performance"]').first().click();
  await page.waitForURL(/\/performance/);
  await page.waitForTimeout(3000);
  await expect(page.getByText('ZG0001')).toHaveCount(0);
});


test('both sign-out handlers reload the document, so no book rows stay in memory', async () => {
  for (const f of ['src/routes/(public)/+layout.svelte', 'src/routes/(algo)/+layout.svelte']) {
    const fn = readFileSync(f, 'utf8').match(/function signOut\(\) \{[\s\S]*?\n {2}\}/)?.[0] ?? '';
    expect(fn, f).toContain("window.location.assign('/about')");
    expect(fn, f).toContain('sealCache()');
  }
});

test('the breakdown TOTAL day P&L follows the account filter', async () => {
  const src = readFileSync('src/lib/NavBreakdown.svelte', 'utf8');
  expect(src).toContain('sumRows(portfolioStore.positions.rows');
  expect(src).toContain('!accountFilter?.length');
});
