/**
 * Demo /api/accounts/ contract (LIVE, excluded from the gate).
 *
 * Moved out of demo_dhan_dropdown.spec.js: these assert the real server's
 * anonymous guard (auth_or_demo_guard, not jwt_guard), the masked codes and
 * the <3s latency. A mock would only prove the mock.
 *
 * Run: npm run test:e2e:live -- demo_dhan_dropdown.live
 */
import { test, expect } from '@playwright/test';

test.describe('demo /api/accounts/ — Dhan accounts visible anonymously (live)', () => {
  test('accounts endpoint returns D1#### and D2#### without a JWT', async ({ page }) => {
    const t0 = Date.now();
    const r = await page.request.get('/api/accounts/');
    const elapsed = Date.now() - t0;
    expect(elapsed, 'accounts endpoint latency').toBeLessThan(3000);
    expect(r.ok(), `expected 200, got ${r.status()}`).toBe(true);

    const body = await r.json();
    const ids = (body?.accounts || []).map((a) => String(a?.account_id || ''));
    expect(ids, 'D1#### (first Dhan) must be in accounts list').toContain('D1####');
    expect(ids, 'D2#### (second Dhan) must be in accounts list').toContain('D2####');
    for (const id of ids) {
      expect(id, `raw account ID must not appear in demo; got "${id}"`).not.toMatch(/^(DH|ZG|ZJ)\d/);
    }
  });

  test('AccountsController answers 200 to an anonymous request (not jwt_guard 401)', async ({ request }) => {
    const r = await request.get('/api/accounts/');
    expect(r.status(), 'AccountsController must return 200 for anonymous demo').toBe(200);
  });
});
