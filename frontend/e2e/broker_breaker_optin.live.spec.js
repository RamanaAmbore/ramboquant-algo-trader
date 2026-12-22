/**
 * LIVE latency budget for GET /api/admin/broker-health (excluded from the gate).
 *
 * Moved out of broker_breaker_optin.spec.js: a timing assertion against a mocked
 * route measures nothing, so the < 6 s page-to-response budget is only meaningful
 * against the real API. Run: npm run test:e2e:live -- e2e/broker_breaker_optin.live.spec.js
 */
import { test, expect } from '@playwright/test';
import { loginAsAdmin } from './fixtures/auth.js';

test.describe('Broker circuit-breaker opt-in (live)', () => {
  test.beforeEach(async ({ page }) => {
    await loginAsAdmin(page);
  });

  test('Performance — broker-health response under 6 s on the live API', async ({ page }) => {
    const t0 = Date.now();
    const [response] = await Promise.all([
      page.waitForResponse((r) => r.url().includes('/admin/broker-health') && r.status() === 200, { timeout: 25_000 }),
      page.goto('/admin/brokers', { waitUntil: 'domcontentloaded' }),
    ]);
    expect(Date.now() - t0).toBeLessThan(6000);
    const body = await response.json();
    expect(body?.accounts).toBeDefined();
  });
});
