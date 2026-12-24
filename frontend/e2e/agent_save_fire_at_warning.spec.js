/**
 * agent_save_fire_at_warning.spec.js
 *
 * GAP-71 (tracking issue 25): saving an agent whose fire_at_time already
 * passed today returns `warnings[]`; the app must show it as a toast. Opens
 * /orders with every API mocked, drives the real `updateAgent` / `createAgent`
 * exports through the vite module graph and asserts the rendered toast.
 */
import { test, expect } from '@playwright/test';
import { loginAsAdmin } from './fixtures/auth.js';

const BASE = process.env.PLAYWRIGHT_BASE_URL || 'http://localhost:5174';
const MSG = 'fire_at_time 09:30 IST has already passed today; this agent will not fire until tomorrow.';

async function open(page, respBody) {
  await page.route('**/api/agents/**', (route) => {
    if (route.request().method() === 'GET') return route.fulfill({ status: 200, contentType: 'application/json', body: '[]' });
    return route.fulfill({ status: 200, contentType: 'application/json', body: JSON.stringify(respBody) });
  });
  await loginAsAdmin(page);
  await page.goto(`${BASE}/orders`, { waitUntil: 'domcontentloaded', timeout: 30_000 });
  await expect(page.locator('.ssi-input').first()).toBeVisible({ timeout: 15_000 });
}

test.describe('Agent save: fire_at_time already passed (GAP-71)', () => {
  test('updateAgent shows the backend warning as a toast', async ({ page }) => {
    await open(page, { detail: "Agent 'x' updated", warnings: [MSG] });
    await page.evaluate(async () => {
      const api = await import('/src/lib/api.js');
      await api.updateAgent('x', { fire_at_time: '09:30' });
    });
    await expect(page.locator('.rbq-toast-msg', { hasText: /will not fire until tomorrow/ })).toBeVisible({ timeout: 8_000 });
  });

  test('createAgent shows it too; a clean save shows no warning toast', async ({ page }) => {
    await open(page, { detail: "Agent 'y' created", warnings: [MSG] });
    await page.evaluate(async () => {
      const api = await import('/src/lib/api.js');
      await api.createAgent({ slug: 'y' });
    });
    await expect(page.locator('.rbq-toast-msg', { hasText: /09:30 IST has already passed/ })).toBeVisible({ timeout: 8_000 });
  });

  test('no warnings key: no warning toast', async ({ page }) => {
    await open(page, { detail: "Agent 'z' updated" });
    await page.evaluate(async () => {
      const api = await import('/src/lib/api.js');
      await api.updateAgent('z', { fire_at_time: '23:00' });
    });
    await expect(page.locator('.rbq-toast-msg', { hasText: /will not fire/ })).toHaveCount(0);
  });
});
