// Simulator iterations list + detail share one set of format helpers and global .er-* colours.
// Every API is mocked; runs at 375 and 1400.
import { test, expect } from '@playwright/test';

const b64 = (o) => Buffer.from(JSON.stringify(o)).toString('base64url');
const JWT = `${b64({ alg: 'none' })}.${b64({ sub: 'rambo', role: 'designated', display_name: 'Rambo', exp: 4102444800 })}.x`;
const IT = {
  id: 7, slug: 'it-7', iteration_index: 1, iterations_total: 1, regime: 'extreme-crash', seed: 42,
  started_at: '2026-12-01T04:00:00Z', ended_at: '2026-12-01T04:03:05Z', end_reason: 'time_limit',
  summary: { total_pnl_remaining: 1500, total_fees: 100, net_pnl_remaining: 1400, hung_positions: 1, lifespan_exhausted_agents: [] },
};

async function open(page, width, url, routes) {
  await page.setViewportSize({ width, height: 900 });
  await page.addInitScript((t) => {
    sessionStorage.setItem('ramboq_token', t);
    sessionStorage.setItem('ramboq_user', JSON.stringify({ username: 'rambo', role: 'designated', display_name: 'Rambo' }));
  }, JWT);
  await page.route('**/api/**', (r) => r.fulfill({ status: 200, contentType: 'application/json', body: '{}' }));
  for (const [pat, body] of routes) {
    await page.route(pat, (r) => r.fulfill({ status: 200, contentType: 'application/json', body: JSON.stringify(body) }));
  }
  await page.routeWebSocket('**/ws/**', (ws) => ws.close());
  await page.goto(url, { waitUntil: 'domcontentloaded' });
}

for (const width of [375, 1400]) {
  test.describe(`sim iterations shared format @${width}px`, () => {
    test('list: duration, end-reason colour and P&L render', async ({ page }) => {
      await open(page, width, '/admin/simulator/iterations', [['**/api/simulator/iterations?*', [IT]]]);
      const er = page.locator('td.er', { hasText: 'time_limit' });
      await expect(er).toBeVisible();
      const st = await er.evaluate((el) => { const c = getComputedStyle(el); return [c.textTransform, c.fontWeight]; });
      expect(st).toEqual(['uppercase', '700']);
      await expect(page.locator('tr.iter-row')).toContainText('3m 5s');
      await expect(page.locator('tr.iter-row')).toContainText('2K');
    });

    test('detail: same helpers via the slug page', async ({ page }) => {
      await open(page, width, '/admin/simulator/iterations/it-7', [['**/api/simulator/iterations/it-7', IT]]);
      const er = page.locator('td.er', { hasText: 'time_limit' });
      await expect(er).toBeVisible();
      await expect(page.locator('tr', { has: page.locator('th', { hasText: 'Duration' }) })).toContainText('3m 5s');
      expect(await er.evaluate((el) => getComputedStyle(el).textTransform)).toBe('uppercase');
    });

    test('detail: Metadata and Summary titles are shared CardHeaders without a divider', async ({ page }) => {
      await open(page, width, '/admin/simulator/iterations/it-7', [['**/api/simulator/iterations/it-7', IT]]);
      await expect(page.locator('.card .card-header .ch-title')).toHaveText(['Metadata', 'Summary']);
      await expect(page.locator('.card .card-header .ch-sep')).toHaveCount(0);
      await expect(page.locator('.card-title')).toHaveCount(0);
    });
  });
}
