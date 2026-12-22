/**
 * GET /api/market/outlook response contract (LIVE, excluded from the gate).
 *
 * Moved from market_page_outlook_tab.spec.js: it asserts the real endpoint's
 * documented response keys. A mocked route would only prove the mock.
 */
import { test, expect } from '@playwright/test';

test.describe('Market outlook API contract (live)', () => {
  test('GET /api/market/outlook returns the documented response shape', async ({ page }) => {
    const res = await page.request.get('/api/market/outlook');
    expect(res.ok()).toBeTruthy();
    const body = await res.json();
    expect(body).toHaveProperty('content');
    expect(body).toHaveProperty('cycle_date');
    expect(body).toHaveProperty('refreshed_at');
    expect(body).toHaveProperty('stale');
    expect(body).toHaveProperty('source');
    expect(typeof body.content).toBe('string');
  });

});
