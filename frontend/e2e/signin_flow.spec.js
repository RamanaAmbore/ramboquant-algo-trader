/**
 * Signin → admin landing flow (form driven, login mocked).
 *
 * Drives the real /signin form: fill username and password, submit, and
 * land in the admin site. /api/auth/login and /api/auth/whoami are mocked, so
 * the spec does not hit the 5/min production rate limit and needs no
 * credentials. Admin landing is /pulse (signin/+page.svelte: designated ->
 * /admin/derivatives, everyone else -> /pulse).
 */

import { test, expect } from '@playwright/test';
import { mockPulseEnv } from './fixtures/pulseEnv.js';
import { capsForRole } from '../src/lib/rbac.js';

const TIMEOUT = 15_000;
const KNOWN_MODES = ['live', 'paper', 'shadow', 'sim', 'replay'];

test.describe('Signin flow → admin landing', () => {
  test('Form login → /pulse → mode chip, no DEMO badge, admin navbar @desktop-only', async ({ page }) => {
    await page.context().route('**/api/auth/login', (route) => route.fulfill({
      status: 200, contentType: 'application/json',
      body: JSON.stringify({
        access_token: 'e2e-signin-token', username: 'rambo', role: 'admin',
        display_name: 'Rambo', must_change_password: false,
      }),
    }));
    await page.context().route('**/api/auth/whoami', (route) => route.fulfill({
      status: 200, contentType: 'application/json',
      body: JSON.stringify({ role: 'admin', caps: capsForRole('admin') }),
    }));
    await mockPulseEnv(page);
    await page.route('**/api/admin/execution/mode**', (route) => route.fulfill({
      status: 200, contentType: 'application/json',
      body: JSON.stringify({ mode: 'paper', branch: 'dev', allowed_modes: ['paper', 'live'], live_locked: true }),
    }));

    await page.goto('/signin', { waitUntil: 'domcontentloaded' });
    await page.locator('#s-user, input[name="username"]').first().fill('rambo');
    await page.locator('#s-pass, input[name="password"]').first().fill('admin1234');
    // Scope to .btn-primary: the tab strip also has a "Sign In" button.
    await page.locator('button.btn-primary').first().click();

    await page.waitForURL(/\/pulse$/, { timeout: TIMEOUT });

    const modeChip = page.locator('.mode-trigger').first();
    await expect(modeChip).toBeVisible({ timeout: TIMEOUT });
    await expect(modeChip).toHaveAttribute('data-mode', /.+/, { timeout: TIMEOUT });
    const dataMode = await modeChip.getAttribute('data-mode');
    expect(KNOWN_MODES, `expected known mode chip; got data-mode='${dataMode}'`).toContain(dataMode);

    // Auth store is populated, so isDemo is false and no DEMO badge shows.
    await expect(page.locator('.algo-mode-demo')).toHaveCount(0);

    // Admin-only navbar links live in the desktop Config dropdown (filtered out in demo).
    await page.locator('.algo-group-trigger', { hasText: 'Config' }).first().click();
    for (const label of ['Settings', 'Brokers', 'Users']) {
      await expect(page.getByRole('menuitem', { name: label, exact: true }), `${label} nav link`).toBeVisible({ timeout: TIMEOUT });
    }
  });
});
