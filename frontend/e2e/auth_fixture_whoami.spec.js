/**
 * Fixture self-test: loginAsAdmin mocks /api/auth/whoami, so the RBAC
 * stores resolve to admin behind a dead API (E2E_API_TARGET=127.0.0.1:9),
 * and a spec's own page.route() on whoami still wins.
 */
import { test, expect } from '@playwright/test';
import { loginAsAdmin } from './fixtures/auth.js';

const BASE = process.env.PLAYWRIGHT_BASE_URL || 'http://localhost:5174';

test.describe('loginAsAdmin whoami mock', () => {
  test('admin history page grants view_audit (no Access denied)', async ({ page }) => {
    await loginAsAdmin(page);
    await page.goto(`${BASE}/admin/history`, { waitUntil: 'domcontentloaded' });
    await expect(page.getByText(/view_audit/i)).toHaveCount(0, { timeout: 15000 });
    await expect(page.getByText(/Access denied/i)).toHaveCount(0);
  });

  test('a spec-level page.route on whoami overrides the default', async ({ page }) => {
    await loginAsAdmin(page);
    await page.route('**/api/auth/whoami', (route) => route.fulfill({
      status: 200, contentType: 'application/json',
      body: JSON.stringify({ role: 'partner', caps: ['view_aggregate'] }),
    }));
    await page.goto(`${BASE}/admin/history`, { waitUntil: 'domcontentloaded' });
    await expect(page.getByText(/view_audit/i).first()).toBeVisible({ timeout: 15000 });
  });
});
