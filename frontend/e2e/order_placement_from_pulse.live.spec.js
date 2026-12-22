/**
 * Order placement from /pulse — LIVE backend check (not gate-eligible).
 *
 * Calls POST /api/orders/ticket with page.request as the logged-in admin, which
 * page.route cannot intercept. Needs the real backend's RBAC: the admin login
 * must be refused by the place_order capability guard with 403. This is a
 * real-backend assertion, so it lives here instead of the dead-proxy gate.
 * The same refusal is covered by backend/tests/test_order_placement_and_nav_rbac_2026_10_31.py
 * ::TestPlaceOrderCapGuardRoleEnforcement.
 */

import { test, expect } from '@playwright/test';
import { loginAsAdmin } from './fixtures/auth.js';

test.describe('Order placement from /pulse — live RBAC refusal', () => {
  test('2b: an admin session is refused by the real backend with the place_order capability error (no order is created)', async ({ page }) => {
    await loginAsAdmin(page);
    const r = await page.request.post('/api/orders/ticket', {
      data: {
        mode: 'paper', side: 'BUY', tradingsymbol: 'RELIANCE', exchange: 'NSE',
        product: 'CNC', order_type: 'LIMIT', variety: 'regular',
        quantity: 1, price: 1.0, trigger_price: null, account: 'ZG0790',
      },
    });
    expect(r.status()).toBe(403);
    expect(await r.text()).toContain("Capability 'place_order' required");
  });
});
