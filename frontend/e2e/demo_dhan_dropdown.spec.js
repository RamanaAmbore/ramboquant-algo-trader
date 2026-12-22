/**
 * Regression guard: demo mode account dropdown must include Dhan accounts
 * (D1####, D2####) even when those brokers have zero positions/holdings.
 *
 * Root cause (2026-07-03): AccountsController used jwt_guard, which 401s
 * anonymous demo sessions, so the connStatus poller never got accounts and
 * the dropdown union (positions/holdings rows only) hid Dhan at zero rows.
 * Fix: auth_or_demo_guard on the backend and the demo connStatus poller
 * populates masked codes. The server contract is covered in
 * demo_dhan_dropdown.live.spec.js; this spec covers the UI on mocks.
 */
import { test, expect } from '@playwright/test';
import { visitAnonymous } from './fixtures/auth.js';
import { mockPulseEnv, PULSE_BOOK } from './fixtures/pulseEnv.js';

const TIMEOUT = 15_000;

test.describe('demo /pulse account dropdown — Dhan accounts visible', () => {
  test.beforeEach(async ({ page }) => {
    await visitAnonymous(page);
    // Demo rows arrive with masked accounts; the book's raw ZG0790 must not reach the UI.
    await mockPulseEnv(page, { rows: PULSE_BOOK.map((r) => ({ ...r, account: 'ZG####' })) });
    // Demo branch: anonymous visitors on main see the demo layout.
    await page.route(/\/api\/charts\/paper-status/, (r) =>
      r.fulfill({ status: 200, contentType: 'application/json',
        body: JSON.stringify({ branch: 'main', enabled: false, open_order_count: 0 }) }));
    // Masked accounts, as the anonymous demo serves them.
    await page.route(/\/api\/accounts\/?(\?.*)?$/, (r) =>
      r.fulfill({ status: 200, contentType: 'application/json', body: JSON.stringify({
        accounts: [
          { account_id: 'D1####', broker: 'dhan' },
          { account_id: 'D2####', broker: 'dhan' },
          { account_id: 'ZG####', broker: 'kite' },
        ],
      }) }));
  });

  test('account picker on /pulse lists D1#### and D2#### in demo', async ({ page }) => {
    await page.goto('/pulse', { waitUntil: 'domcontentloaded' });

    const picker = page.getByLabel('Filter Positions by broker account').first();
    await expect(picker, 'account picker renders on /pulse').toBeVisible({ timeout: TIMEOUT });
    await picker.click();

    const optionsText = await page.getByRole('option').allTextContents();
    expect(optionsText.length, 'account picker lists options').toBeGreaterThan(0);
    const joined = optionsText.join(' ');
    expect(joined, 'D1#### (first Dhan) must appear in account picker').toContain('D1####');
    expect(joined, 'D2#### (second Dhan) must appear in account picker').toContain('D2####');
    expect(joined, `raw account ids must not leak in demo; options: ${joined}`).not.toMatch(/\b(DH|ZG|ZJ)\d/);
  });
});
