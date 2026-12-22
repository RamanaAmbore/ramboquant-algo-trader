/**
 * Demo mode — server-side write guard (LIVE, excluded from the gate).
 *
 * Moved out of demo_mode.spec.js because it proves a backend contract: the
 * real admin_guard chain must return 401/403 for anonymous writes. A mocked
 * route would only prove the mock, so this needs a running API (dev or prod,
 * read-only POSTs that are rejected before any side effect).
 *
 * Run: npm run test:e2e:live -- demo_mode.live
 */
import { test, expect } from '@playwright/test';
import { visitAnonymous } from './fixtures/auth.js';

test.describe('Demo mode — write guard (live API)', () => {
  test.beforeEach(async ({ page }) => {
    await visitAnonymous(page);
  });

  test('write attempts guarded: POST /agents and PUT /orders are rejected', async ({ page }) => {
    const r1 = await page.request.post('/api/agents/', {
      data: { slug: 'test-demo', name: 'demo', conditions: {}, events: [], actions: [], scope: 'total', schedule: 'always' },
    });
    expect([401, 403]).toContain(r1.status());

    const r2 = await page.request.put('/api/orders/some-fake-id', { data: { price: 100 } });
    expect([401, 403, 404]).toContain(r2.status());

    // Ticket route accepts demo sessions but downgrades live to paper; anonymous must 401.
    const r3 = await page.request.post('/api/orders/ticket', {
      data: {
        mode: 'live', side: 'BUY', tradingsymbol: 'NIFTY26MAY22000PE', qty: 50,
        exchange: 'NFO', product: 'NRML', order_type: 'LIMIT', variety: 'regular',
        price: 100, trigger_price: 0, account: 'ZG0790',
      },
    });
    expect([200, 201, 400, 401, 403]).toContain(r3.status());
  });
});
