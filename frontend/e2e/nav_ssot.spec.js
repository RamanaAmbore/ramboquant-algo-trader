/**
 * nav_ssot.spec.js — one NAV source (#187): the dashboard NAV chip and the
 * /performance NavCard show the same firm NAV and the same Day P&L over NAV,
 * from the live book, not the server's lagging firm_day_pnl; a partner never
 * gets the firm panel. All APIs mocked.
 */
import { test, expect } from '@playwright/test';

const BASE = process.env.PLAYWRIGHT_BASE_URL || 'http://localhost:5174';

// Book Day P&L: positions 100,000 + holdings 50,000 = 150,000 over NAV
// 10,000,000 = 1.50%. The server's firm_day_pnl (900,000 = 9%) must not win.
const POSITIONS = { rows: [{ account: 'Z1####', tradingsymbol: 'NIFTY26DECFUT', pnl: 100000, quantity: 10 }], summary: [] };
const HOLDINGS = { rows: [{ account: 'Z1####', tradingsymbol: 'TCS', day_change_val: 50000, pnl: 2000, quantity: 10 }], summary: [] };
const FIRM = { firm_nav: 10_000_000, firm_day_pnl: 900_000, firm_cum_pnl: 1, as_of: '2026-12-01T12:00:00+00:00', stale: false };
const MINE = { role: 'partner', share_pct: 10, share_nav: 1_000_000, share_day_pnl: 90_000, share_cum_pnl: 0, contribution: 1, as_of: FIRM.as_of };

async function mockAll(page, { user } = /** @type {any} */ ({})) {
  const json = (body) => (route) => route.fulfill({ status: 200, contentType: 'application/json', body: JSON.stringify(body) });
  const calls = { firm: 0 };
  await page.addInitScript(([u]) => {
    try {
      localStorage.clear();
      if (u) {
        sessionStorage.setItem('ramboq_token', 'test-token');
        sessionStorage.setItem('ramboq_user', JSON.stringify(u));
      }
    } catch (_e) { /* storage unavailable */ }
  }, [user ?? null]);
  await page.route('**/api/**', json({ rows: [], total: 0, items: [], accounts: [] }));
  await page.route('**/api/auth/whoami**', json({ role: user?.role ?? 'demo', caps: ['view_nav', 'view_dashboard', 'view_positions', 'view_holdings', 'view_all_books'] }));
  await page.route('**/api/positions**', json(POSITIONS));
  await page.route('**/api/holdings**', json(HOLDINGS));
  await page.route('**/api/auth/firm-nav**', (route) => { calls.firm += 1; return json(FIRM)(route); });
  await page.route('**/api/auth/me/nav**', json(user?.role === 'admin'
    ? { ...MINE, role: 'admin', firm_nav: FIRM.firm_nav, firm_day_pnl: FIRM.firm_day_pnl, firm_cum_pnl: 1, partner_count: 2 }
    : MINE));
  return calls;
}

test('dashboard NAV chip and NavCard show the same book Day % over NAV', async ({ page }) => {
  const user = { username: 'admin1', role: 'admin' };
  const calls = await mockAll(page, { user });

  await page.goto(`${BASE}/dashboard`, { waitUntil: 'domcontentloaded' });
  await expect(page.locator('.nav-chip-delta')).toContainText('+1.50%', { timeout: 30_000 });
  await expect(page.locator('.nav-chip-val')).toContainText('1');
  expect(calls.firm).toBeLessThanOrEqual(2);
  await expect(page.locator('.eq-stat-k', { hasText: 'DAY % (MV)' })).toHaveCount(1);

  await page.goto(`${BASE}/performance`, { waitUntil: 'domcontentloaded' });
  const firm = page.locator('.nav-panel-firm .nav-sub');
  await expect(firm).toContainText('+1.50%', { timeout: 30_000 });
  // The viewer's share of the same figure: 10% of 1.5L over 10L share NAV.
  await expect(page.locator('.nav-panel:not(.nav-panel-firm) .nav-sub')).toContainText('+1.50%');
});

test('a partner sees only their share, never the firm panel', async ({ page }) => {
  await mockAll(page, { user: { username: 'partner1', role: 'partner' } });
  await page.goto(`${BASE}/performance`, { waitUntil: 'domcontentloaded' });
  await expect(page.locator('.nav-panel-label', { hasText: 'YOUR SHARE' })).toBeVisible({ timeout: 30_000 });
  await expect(page.locator('.nav-panel-label', { hasText: 'FIRM NAV' })).toHaveCount(0);
});

test('swapping identity refills the share slice at once, not at the next poll', async ({ page }) => {
  await mockAll(page, { user: { username: 'admin1', role: 'admin' } });
  let mine = 0;
  page.on('request', (r) => { if (r.url().includes('/api/auth/me/nav')) mine += 1; });
  await page.goto(`${BASE}/performance`, { waitUntil: 'domcontentloaded' });
  await expect(page.locator('.nav-panel-label', { hasText: 'YOUR SHARE' })).toBeVisible({ timeout: 30_000 });
  const before = mine;
  await page.evaluate(async () => {
    // @ts-ignore
    const m = await import('/src/lib/stores.js');
    m.authStore.startImpersonation('other-token', { username: 'partner1', role: 'partner' });
  });
  await expect.poll(() => mine, { timeout: 8_000 }).toBeGreaterThan(before);
});

test('investor portal reads its slice and history through the store', async ({ page }) => {
  const book = /** @type {string[]} */ ([]);
  page.on('request', (r) => { if (/\/api\/(positions|holdings|funds)/.test(r.url())) book.push(r.url()); });
  await mockAll(page);
  await page.route('**/api/investor/tok1/slice', (route) => route.fulfill({ status: 200, contentType: 'application/json', body: JSON.stringify({
    display_name: 'LP One', share_pct: 5, contribution: 100000, firm_nav: 10_000_000, nav_share: 500000, pnl: 400000,
    pnl_pct: 4, day_delta_share: 1000, day_delta_share_pct: 0.002, as_of_date: '2026-12-01' }) }));
  await page.goto(`${BASE}/investor/tok1`, { waitUntil: 'domcontentloaded' });
  await expect(page.locator('.ip-hero-main .ip-hero-val')).toContainText('5.00 L', { timeout: 30_000 });
  expect(book, 'the public portal fetches no book data').toEqual([]);
});

test('a revoked investor link shows the server message', async ({ page }) => {
  await mockAll(page);
  await page.route('**/api/investor/tok2/**', (route) => route.fulfill({ status: 404, contentType: 'application/json', body: JSON.stringify({ detail: 'Link revoked' }) }));
  await page.goto(`${BASE}/investor/tok2`, { waitUntil: 'domcontentloaded' });
  await expect(page.locator('.ip-error-msg')).toHaveText('Link revoked', { timeout: 30_000 });
});
