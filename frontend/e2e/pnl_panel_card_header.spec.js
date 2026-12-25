// #30 — PnlPanel (By agent attribution) head is the shared CardHeader: info icon + refreshed-at stamp in the left
// zone, no hand-rolled .pnl-header. Opens /dashboard > Performance > By agent with every /api call mocked.
import { test, expect } from '@playwright/test';

const b64 = (o) => Buffer.from(JSON.stringify(o)).toString('base64url');
const JWT = `${b64({ alg: 'none' })}.${b64({ sub: 'rambo', role: 'designated', exp: 4102444800 })}.x`;

test('PnlPanel head: CardHeader with info hint, timestamp, no wrap', async ({ page }) => {
  await page.addInitScript((t) => {
    sessionStorage.setItem('ramboq_token', t);
    sessionStorage.setItem('ramboq_user', JSON.stringify({ username: 'rambo', role: 'designated' }));
  }, JWT);
  await page.route('**/api/**', (r) => r.fulfill({ status: 200, contentType: 'application/json', body: '{}' }));
  await page.route('**/api/admin/pnl/by-agent**', (r) => r.fulfill({ status: 200, contentType: 'application/json',
    body: JSON.stringify({ agents: [{ agent_slug: 'a1', agent_name: 'Agent One', orders: 3, filled: 2, gross_pnl: 120, win_pct: 50, avg_slippage: 0.1 }] }) }));
  await page.routeWebSocket('**/ws/**', (ws) => ws.close());
  await page.goto('/dashboard', { waitUntil: 'domcontentloaded' });
  await page.getByText('Performance', { exact: true }).first().click();
  const toggle = page.getByRole('button', { name: /By agent/ });
  await expect(async () => {   // the click can land before hydration; retry until the panel is open
    if (!(await toggle.locator('.chevron.open').count())) await toggle.click();
    await expect(toggle.locator('.chevron.open')).toHaveCount(1, { timeout: 1000 });
  }).toPass({ timeout: 15_000 });
  const hdr = page.locator('.card-header:has(+ .filter-bar), .card-header:has(+ .err-banner)').first();
  await expect(hdr).toBeVisible({ timeout: 15_000 });
  await expect(hdr.locator('.ch-left .info-hint, .ch-left [class*="info"]').first()).toBeVisible();
  await expect(hdr.locator('.ch-ts')).toHaveCount(1, { timeout: 10_000 });
  await expect(hdr.locator('.ch-title')).toHaveCount(0);
  await expect(page.locator('.pnl-header')).toHaveCount(0);
  const m = await hdr.evaluate((h) => ({ h: h.getBoundingClientRect().height, over: document.documentElement.scrollWidth - document.documentElement.clientWidth }));
  expect(m.h).toBeLessThan(40);
  expect(m.over).toBeLessThanOrEqual(0);
});
