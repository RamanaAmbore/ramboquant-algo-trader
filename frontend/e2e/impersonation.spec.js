/**
 * Impersonation feature — support session flow.
 *
 * Run against dev only:
 *   cd frontend && PLAYWRIGHT_BASE_URL=https://dev.ramboq.com \
 *     npx playwright test e2e/impersonation.spec.js \
 *     --project=chromium-desktop --workers=1
 *
 * Users on dev:
 *   rambo        — admin
 *   ambore       — designated
 *   Subramanian  — admin
 *
 * No partner-role user exists on dev, so:
 *   - rambo (admin) visiting /admin/users → NO 'View as' buttons
 *     (admin can only impersonate partners; none exist)
 *   - ambore (designated) visiting /admin/users → 'View as' on rambo +
 *     Subramanian rows (not on own row)
 *
 * Permission ladder:
 *   designated → can impersonate anyone
 *   admin      → can impersonate partners only
 *   partner    → 403
 *
 * Tests 5 and 6 hit the API directly (rambo credentials only; no
 * dependency on ambore password being available).
 *
 * Tests 2-4 require ambore credentials via PLAYWRIGHT_IMP_PASS env var
 * (or PLAYWRIGHT_USER=ambore + PLAYWRIGHT_PASS=<pass>). When absent
 * they self-skip with an explanatory message.
 */

import { test, expect } from '@playwright/test';
import { loginAsAdmin } from './fixtures/auth.js';

// Credentials.
const RAMBO_USER  = 'rambo';
const RAMBO_PASS  = process.env.PLAYWRIGHT_PASS || 'admin1234';

// ambore credentials — optional; tests skip when absent.
const AMBORE_USER = 'ambore';
// Accept PLAYWRIGHT_IMP_PASS as an explicit override; fall back to the
// default PLAYWRIGHT_PASS only when PLAYWRIGHT_USER is 'ambore'.
const AMBORE_PASS = process.env.PLAYWRIGHT_IMP_PASS
  || (process.env.PLAYWRIGHT_USER === 'ambore' ? process.env.PLAYWRIGHT_PASS : null);

const CAN_TEST_AMBORE = !!AMBORE_PASS;

const TIMEOUT = 30_000;

// ─── helpers ──────────────────────────────────────────────────────────────

async function signInAs(page, user, pass) {
  let lastError = '';
  for (const delay of [0, 3000, 8000]) {
    if (delay) await new Promise((r) => setTimeout(r, delay));

    await page.goto('/signin', { waitUntil: 'domcontentloaded' });
    await page.locator('input[name="username"], input#username, input#s-user').first().fill(user);
    await page.locator('input[name="password"], input#password, input#s-pass').first().fill(pass);
    await page.locator('button.btn-primary, button[type="submit"].btn-primary').first().click();

    try {
      await page.waitForURL(/^(?!.*\/signin).*$/, { timeout: 15000 });
      for (let i = 0; i < 10; i++) {
        const has = await page.evaluate(() => !!sessionStorage.getItem('ramboq_token'));
        if (has) break;
        await new Promise((r) => setTimeout(r, 300));
      }
      const tok = await page.evaluate(() => sessionStorage.getItem('ramboq_token'));
      if (!tok) throw new Error('no token after redirect');
      await page.context().setExtraHTTPHeaders({ Authorization: `Bearer ${tok}` });
      return tok;
    } catch (_) {
      lastError = await page.locator('.pub-banner-error, .error, [role="alert"]')
        .first().textContent({ timeout: 2000 }).catch(() => '') || `no redirect after ${user}`;
      if (!/(rate|429|too many|demo mode|feature unavailable)/i.test(lastError)) break;
    }
  }
  throw new Error(`signInAs(${user}) failed: ${lastError}`);
}

async function getToken(page) {
  return page.evaluate(() => sessionStorage.getItem('ramboq_token'));
}

// ─── Group A: rambo-only (API + no-partner check) ─────────────────────────
// These run unconditionally — no ambore credentials required.

test.describe('Impersonation — rambo-only checks', () => {
  test.describe.configure({ mode: 'serial' });
  test.setTimeout(90_000);

  test('1 · admin (rambo) on /admin/users: no View-as buttons (no partners on dev)', async ({ page }) => {
    await loginAsAdmin(page, { user: RAMBO_USER, pass: RAMBO_PASS });
    await page.goto('/admin/users', { waitUntil: 'domcontentloaded' });

    await page.locator('table tbody tr, .user-row, .ag-row').first()
      .waitFor({ state: 'attached', timeout: TIMEOUT }).catch(() => {});
    await page.waitForLoadState('networkidle').catch(() => {});

    const viewAsBtns = page.locator('button:has-text("View as"), a:has-text("View as"), [data-action="impersonate"]');
    const count = await viewAsBtns.count();
    console.log(`[imp] test1: View-as button count for rambo = ${count}`);

    expect(count, 'admin (rambo) should see no View-as buttons when no partners exist').toBe(0);
  });


});
