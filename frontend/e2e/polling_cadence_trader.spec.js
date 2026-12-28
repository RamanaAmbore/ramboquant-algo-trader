/**
 * polling_cadence_trader.spec.js (#91, CFG-10)
 *
 * A trader session gets 403 from /api/admin/settings. The layout reads its
 * polling.* cadence from /api/settings/polling instead, so the server value
 * (not the 60 s in-code default) drives the order fill-watch poller.
 */
import { test, expect } from '@playwright/test';
import { mockChartPageEnv } from './fixtures/chartPageEnv.js';
import { capsForRole } from '../src/lib/rbac.js';

const json = (route, body, status = 200) => route.fulfill({ status, contentType: 'application/json', body: JSON.stringify(body) });

test('trader session polls at the server-configured cadence', async ({ page }) => {
  await page.clock.install({ time: new Date('2026-12-30T11:00:00+05:30') });
  await mockChartPageEnv(page);
  let pollingReads = 0;
  let orderReads = 0;
  await page.route('**/api/auth/whoami', (r) => json(r, { username: 'rambo', role: 'trader', caps: capsForRole('trader') }));
  await page.route('**/api/admin/settings**', (r) => json(r, { detail: "Capability 'view_settings_readonly' required" }, 403));
  await page.route('**/api/settings/polling**', (r) => {
    pollingReads += 1;
    return json(r, [{ key: 'polling.slow_ms', value: 2000, default_value: 60000 }]);
  });
  await page.route((u) => u.pathname === '/api/orders/', (r) => { orderReads += 1; return json(r, { rows: [] }); });
  await page.route('**/api/orders/algo/recent**', (r) => json(r, []));

  await page.goto('/charts', { waitUntil: 'domcontentloaded' });
  await expect.poll(() => pollingReads, { timeout: 20_000 }).toBeGreaterThan(0);
  await expect.poll(() => orderReads, { timeout: 20_000 }).toBeGreaterThan(0);
  const before = orderReads;
  for (let i = 0; i < 5; i++) {
    await page.clock.runFor(2000);
    await page.waitForTimeout(100);
  }
  expect(orderReads - before).toBeGreaterThanOrEqual(3);
});
