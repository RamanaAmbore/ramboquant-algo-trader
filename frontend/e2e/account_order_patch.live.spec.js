/**
 * account_order_patch.live.spec.js — LIVE-ONLY (excluded from the gate).
 *
 * Moved out of account_order.spec.js: the PATCH test writes the real
 * `broker_accounts.display_order` on the shared dev backend and reads
 * back the server's order-cache invalidation. That needs a live API and
 * mutates real state, so it cannot run behind the dead API proxy. The
 * same invalidation logic is covered by backend pytest.
 *
 * Run: cd frontend && npm run test:e2e:live -- e2e/account_order_patch.live.spec.js
 */
import { test, expect } from '@playwright/test';
import { loginAsAdmin } from './fixtures/auth.js';

async function fetchOrderMap(page) {
  try {
    const resp = await page.request.get('/api/admin/brokers/order');
    if (!resp.ok()) return null;
    return await resp.json();
  } catch {
    return null;
  }
}

test.describe('Canonical account display order (live write)', () => {
  test.beforeEach(async ({ page }) => {
    await loginAsAdmin(page);
  });

  // 4. After PATCH display_order for DH6847, the order map reflects the change
  test('PATCH display_order updates order map without reload', async ({ page }) => {
    await page.goto('/dashboard', { waitUntil: 'domcontentloaded' });

    // Fetch the current order map — DH6847 should be at 999.
    const mapBefore = await fetchOrderMap(page);
    expect(mapBefore, 'GET /api/admin/brokers/order must return the order map').not.toBeNull();
    expect(mapBefore, 'DH6847 must be in the order map').toHaveProperty('DH6847');

    const originalOrder = mapBefore['DH6847'];
    expect(originalOrder).toBe(999);

    // PATCH DH6847 to mid-tier (display_order=50).
    const patchResp = await page.request.patch('/api/admin/brokers/DH6847', {
      data: { display_order: 50 },
    });
    expect(patchResp.ok()).toBe(true);

    // The PATCH triggers invalidate_account_order_cache() on the server.
    // GET the order map again — should now reflect 50.
    const mapAfter = await fetchOrderMap(page);
    expect(mapAfter).not.toBeNull();
    expect(mapAfter['DH6847']).toBe(50);

    // Restore original value so subsequent test runs stay stable.
    await page.request.patch('/api/admin/brokers/DH6847', {
      data: { display_order: originalOrder },
    });

    // Verify restore.
    const mapRestored = await fetchOrderMap(page);
    expect(mapRestored?.['DH6847']).toBe(originalOrder);
  });
});
