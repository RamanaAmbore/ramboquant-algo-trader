// Sprint 2 phase B2 — page-open smoke for every route file touched by the token/primitive adoption
// (colours, z-index, font-size, Notice/Switch/CloseIcon, breakpoints). Each page opens with every API
// mocked to `{}` at 320 and 1400: it must stay on its route, show its root container, throw no page
// error and never overflow horizontally. Computed-value parity lives in routes_token_adoption_parity.spec.js.
import { test, expect } from '@playwright/test';
import { readFileSync } from 'node:fs';

const b64 = (o) => Buffer.from(JSON.stringify(o)).toString('base64url');
const JWT = `${b64({ alg: 'none' })}.${b64({ sub: 'rambo', role: 'designated', display_name: 'Rambo', exp: 4102444800 })}.x`;

const ALGO = [
  '/dashboard', '/admin', '/admin/audit', '/admin/brokers', '/admin/derivatives', '/admin/health', '/admin/history',
  '/admin/mcp', '/admin/metrics', '/admin/settings', '/admin/simulator/iterations', '/admin/simulator/iterations/x',
  '/admin/statements', '/admin/tokens', '/admin/execution', '/automation', '/automation/guide', '/orders',
  '/showcase', '/strategies', '/strategies/1', '/activity',
];
const PUBLIC = ['/', '/about', '/market', '/contact', '/faq', '/signin', '/auth/reset', '/auth/change-password', '/investor/mock-token-e2e'];

// Generic empty envelope: every list key a page may read `.length` on is present and empty.
const EMPTY_ENVELOPE = JSON.stringify({ rows: [], points: [], series: [], history: [], items: [], accounts: [], summary: [], data: [], events: [], orders: [] });

// MarketCycleCard on /admin/health reads days[].stages[]; the generic envelope has no such shape.
const MARKET_CYCLE = readFileSync(new URL('./fixtures/marketCycle.json', import.meta.url), 'utf8');

async function prep(page, width, auth) {
  await page.setViewportSize({ width, height: 800 });
  if (auth) {
    await page.addInitScript((t) => {
      sessionStorage.setItem('ramboq_token', t);
      sessionStorage.setItem('ramboq_user', JSON.stringify({ username: 'rambo', role: 'designated', display_name: 'Rambo' }));
    }, JWT);
  }
  // Unknown endpoints answer an empty envelope; list-shaped endpoints answer `[]` (registered after => matched first).
  await page.route('**/api/**', (r) => r.fulfill({ status: 200, contentType: 'application/json', body: EMPTY_ENVELOPE }));
  for (const pat of ['**/api/simulator/iterations*', '**/api/admin/grammar/tokens*', '**/api/agents/', '**/api/orders/', '**/api/news/', '**/api/admin/brokers', /\/api\/admin\/settings\/(\?.*)?$/, /\/api\/watchlist\/$/, /\/api\/admin\/exchange-schedule(\?.*)?$/, '**/api/admin/alerts/history*', '**/api/orders/events/recent*', '**/api/agents/events/recent*', '**/api/logs/unified*', '**/api/orders/algo/recent*', '**/api/admin/pnl/by-agent*', '**/api/admin/pnl/benchmarks*', '**/api/orders/chases/active*', '**/api/simulator/recordings*', '**/api/simulator/scenarios*', '**/api/simulator/events/recent*', '**/api/simulator/orders/recent*', '**/api/simulator/ticks/recent*', '**/api/orders/gtts/*', '**/api/admin/logs*']) {
    await page.route(pat, (r) => r.fulfill({ status: 200, contentType: 'application/json', body: '[]' }));
  }
  await page.route('**/api/admin/market-cycle*', (r) => r.fulfill({ status: 200, contentType: 'application/json', body: MARKET_CYCLE }));
  await page.route('**/api/investor/*/slice', (r) => r.fulfill({ status: 200, contentType: 'application/json', body: JSON.stringify({
    display_name: 'Test Partner', share_pct: 4.25, contribution: 1000000, firm_nav: 42000000, nav_share: 1785000,
    pnl: 285000, pnl_pct: 0.19, day_delta_share: 12500, day_delta_share_pct: 0.007, as_of_date: '2026-09-26' }) }));
  await page.route('**/api/investor/*/history*', (r) => r.fulfill({ status: 200, contentType: 'application/json', body: JSON.stringify({ rows: [] }) }));
  await page.routeWebSocket('**/ws/**', (ws) => ws.close());
}

for (const width of [320, 1400]) {
  for (const url of ALGO) {
    test(`algo ${url} opens @${width}px`, async ({ page }) => {
      const errors = [];
      page.on('pageerror', (e) => errors.push(String(e)));
      await prep(page, width, true);
      await page.goto(url, { waitUntil: 'domcontentloaded' });
      await expect(page.locator('.algo-content').first()).toBeVisible();
      expect(new URL(page.url()).pathname).toBe(url);
      expect(await page.evaluate(() => document.documentElement.scrollWidth - document.documentElement.clientWidth)).toBeLessThanOrEqual(0);
      expect(errors).toEqual([]);
    });
  }
  for (const url of PUBLIC) {
    test(`public ${url} opens @${width}px`, async ({ page }) => {
      const errors = [];
      page.on('pageerror', (e) => errors.push(String(e)));
      await prep(page, width, false);
      await page.goto(url, { waitUntil: 'domcontentloaded' });
      await expect(page.locator('main, .ip-page').first()).toBeVisible();
      expect(new URL(page.url()).pathname).toBe(url);
      expect(await page.evaluate(() => document.documentElement.scrollWidth - document.documentElement.clientWidth)).toBeLessThanOrEqual(0);
      expect(errors).toEqual([]);
    });
  }
}
