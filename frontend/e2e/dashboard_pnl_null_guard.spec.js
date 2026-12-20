// /dashboard PnlAnalysis read `.length` on by_segment/by_account without a guard: a payload missing
// those keys threw a TypeError. A missing field must render as "Unavailable", an empty list as "No data".
import { test, expect } from '@playwright/test';

const b64 = (o) => Buffer.from(JSON.stringify(o)).toString('base64url');
const JWT = `${b64({ alg: 'none' })}.${b64({ sub: 'rambo', role: 'designated', exp: 4102444800 })}.x`;

const BODIES = {
  minimal: '{}',
  empty: JSON.stringify({ rows: [], points: [], by_segment: [], by_account: [], by_symbol: [], daily_series: [], summary: { n_dates: 1 } }),
};

for (const [name, body] of Object.entries(BODIES)) {
  test(`dashboard opens with ${name} mock, no page error`, async ({ page }) => {
    const errors = [];
    page.on('pageerror', (e) => errors.push(String(e)));
    await page.addInitScript((t) => {
      sessionStorage.setItem('ramboq_token', t);
      sessionStorage.setItem('ramboq_user', JSON.stringify({ username: 'rambo', role: 'designated' }));
    }, JWT);
    await page.route('**/api/**', (r) => r.fulfill({ status: 200, contentType: 'application/json', body }));
    await page.routeWebSocket('**/ws/**', (ws) => ws.close());
    const rangeResp = page.waitForResponse((r) => r.url().includes('/api/admin/pnl/range'));
    await page.goto('/dashboard', { waitUntil: 'domcontentloaded' });
    await rangeResp;
    await page.getByText('Performance', { exact: true }).first().click();
    const hint = page.locator('.pnl-wrap .empty-hint, .empty-hint').filter({ hasText: name === 'minimal' ? 'Unavailable.' : 'No data in range.' });
    await expect(hint.first()).toBeVisible();
    expect(errors).toEqual([]);
  });
}
