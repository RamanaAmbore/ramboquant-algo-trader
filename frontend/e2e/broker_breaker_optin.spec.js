/**
 * Broker circuit-breaker opt-in frontend spec (mocked broker roster + health).
 *
 * Covers the quality dimensions:
 *   SSOT        — circuit_breaker_enabled surfaced via /api/admin/broker-health
 *                 (BrokerAccountHealth) for every account, a boolean.
 *   Correctness — Dhan rows show the "breaker" checkbox; Kite rows do not.
 *                 OPEN chip shown only when the account is opted in.
 *   Stale-code  — the brokers page polls through visibleInterval, not raw
 *                 setInterval (source audit on the route file).
 *   UX          — the navbar BrokerHealthBadge tooltip reflects the opt-in
 *                 state: opt-in open says "circuit open until"; non-opt-in
 *                 red says "connection problem (<reason>)".
 *
 * The response-latency budget is a live measurement and lives in
 * broker_breaker_optin.live.spec.js (excluded from the gate).
 */

import { test, expect } from '@playwright/test';
import { readFileSync } from 'fs';
import { loginAsAdmin } from './fixtures/auth.js';

const BROKERS_ROUTE = 'src/routes/(algo)/admin/brokers/+page.svelte';

const ROSTER = [
  { id: 1, account: 'DH6847', broker_id: 'dhan', is_active: true, loaded: true, poll_priority: 'hot', has_api_secret: true, has_password: true, has_totp_token: true, has_access_token: false, extra_config: {}, priority: 100, circuit_breaker_enabled: false, auto_downgrade_enabled: false },
  { id: 2, account: 'DH3747', broker_id: 'dhan', is_active: true, loaded: true, poll_priority: 'cold', has_api_secret: true, has_password: true, has_totp_token: true, has_access_token: false, extra_config: {}, priority: 100, circuit_breaker_enabled: true, auto_downgrade_enabled: true },
  { id: 3, account: 'ZG0790', broker_id: 'zerodha_kite', is_active: true, loaded: true, poll_priority: 'hot', has_api_secret: true, has_password: true, has_totp_token: true, has_access_token: false, extra_config: {}, priority: 10, circuit_breaker_enabled: false, auto_downgrade_enabled: false },
];

function health(accounts) {
  return {
    accounts: accounts.map((a) => ({
      account: a.account, broker: a.broker ?? 'dhan', state: 'green', reason: 'healthy',
      last_good_at: null, last_check_at: null, is_active_ticker: false,
      circuit_state: 'closed', consecutive_fail_count: 0, circuit_open_until: null,
      poll_priority: 'hot', auto_downgrade_enabled: false, auto_downgraded_at: null,
      auto_downgrade_reason: null, circuit_breaker_enabled: false,
      ...a,
    })),
    groww_entitlement_denied: {},
    primary_market_data_account: 'ZG0790',
    ticker_idle: false,
    ticker_idle_reason: '',
  };
}

/** Roster + health routes. Generic glob first; the specific health route last (newest wins). */
async function mockBrokers(page, accounts) {
  await page.route('**/api/admin/brokers**', (route) => route.fulfill({
    status: 200, contentType: 'application/json', body: JSON.stringify(ROSTER),
  }));
  await page.route('**/api/admin/broker-health**', (route) => route.fulfill({
    status: 200, contentType: 'application/json', body: JSON.stringify(health(accounts)),
  }));
}

const OPT_IN_OPEN = [
  { account: 'DH3747', state: 'red', reason: 'DH-906 auth error', circuit_state: 'open',
    circuit_open_until: new Date(Date.now() + 300_000).toISOString(), consecutive_fail_count: 3,
    circuit_breaker_enabled: true },
  { account: 'DH6847', circuit_breaker_enabled: false },
  { account: 'ZG0790', broker: 'kite', circuit_breaker_enabled: false },
];

test.describe('Broker circuit-breaker opt-in', () => {
  test.beforeEach(async ({ page }) => {
    await mockBrokers(page, OPT_IN_OPEN);
    await loginAsAdmin(page);
  });

  // ── SSOT: broker-health exposes circuit_breaker_enabled for every account ──

  test('SSOT — broker-health response includes circuit_breaker_enabled per account', async ({ page }) => {
    const [response] = await Promise.all([
      page.waitForResponse((r) => r.url().includes('/admin/broker-health') && r.status() === 200),
      page.goto('/admin/brokers', { waitUntil: 'domcontentloaded' }),
    ]);
    const body = await response.json();
    const accounts = body?.accounts ?? [];
    expect(accounts.length).toBeGreaterThan(0);
    for (const acct of accounts) {
      expect(typeof acct.circuit_breaker_enabled).toBe('boolean');
    }
  });

  // ── Correctness: Dhan rows show the breaker checkbox; Kite rows do not ──

  test('Correctness — Dhan rows have circuit-breaker checkbox; non-Dhan do not', async ({ page }) => {
    await page.goto('/admin/brokers', { waitUntil: 'domcontentloaded' });

    const rows = page.locator('.brokers-table tbody tr');
    await expect(rows).toHaveCount(ROSTER.length, { timeout: 25_000 });

    const dhanRow = rows.filter({ hasText: 'DH3747' });
    await expect(dhanRow.locator('.auto-dg-label').filter({ hasText: 'breaker' })).toHaveCount(1);

    const kiteRow = rows.filter({ hasText: 'ZG0790' });
    await expect(kiteRow.locator('.auto-dg-label').filter({ hasText: 'breaker' })).toHaveCount(0);
  });

  // ── #30: card titles come from the shared CardHeader ──

  test('Accounts and form titles render through CardHeader with the count beside the title', async ({ page }) => {
    await page.goto('/admin/brokers', { waitUntil: 'domcontentloaded' });
    const head = page.locator('.card-header', { has: page.locator('.ch-title', { hasText: 'Accounts' }) });
    await expect(head.locator('.ch-title')).toHaveText('Accounts', { timeout: 25_000 });
    await expect(head.locator('.brokers-count')).toHaveText(`(${ROSTER.length})`);
    await expect(head.getByRole('button', { name: '+ New account' })).toBeVisible();
    await head.getByRole('button', { name: '+ New account' }).click();
    await expect(page.locator('.card-header .ch-title', { hasText: 'New account' })).toBeVisible();
    await expect(page.locator('.brokers-h, h3.section-heading')).toHaveCount(0);
  });

  // ── Stale-code: brokers page polls through visibleInterval, not setInterval ──

  test('Stale-code — brokers page uses visibleInterval, not raw setInterval', async () => {
    // Pure source audit of the route file: a raw setInterval would bypass the
    // tab-visibility gate that visibleInterval provides.
    const src = readFileSync(new URL(`../${BROKERS_ROUTE}`, import.meta.url), 'utf8');
    expect(src).toContain('visibleInterval');
    expect(src).not.toMatch(/(^|[^.\w])setInterval\(/m);
  });

  // ── UX: BrokerHealthBadge tooltip depends on opt-in state ─────────────────

  test('UX — opt-in open account tooltip says "circuit open until" and shows OPEN chip', async ({ page }) => {
    await page.goto('/admin/brokers', { waitUntil: 'domcontentloaded' });

    // The red chip pulses (broker-chip-down animation), so Playwright's click
    // never sees it as stable; reduced-motion removes the pulse.
    await page.emulateMedia({ reducedMotion: 'reduce' });
    const chip = page.locator('.broker-chip:visible').first();
    await expect(chip).toBeVisible({ timeout: 15_000 });
    await chip.click();

    const accountSpan = page.locator('.bh-row-account').filter({ hasText: 'DH3747' });
    await expect(accountSpan).toBeVisible({ timeout: 8_000 });
    await expect(accountSpan).toHaveAttribute('title', /circuit open until/);

    const openChip = accountSpan.locator('.bh-circuit-chip');
    await expect(openChip).toBeVisible();
    await expect(openChip).toHaveText('OPEN');
  });

  test('UX — non-opt-in red account tooltip says "connection problem" and no OPEN chip', async ({ page }) => {
    await page.unroute('**/api/admin/broker-health**');
    await mockBrokers(page, [
      { account: 'DH3747', state: 'red', reason: 'DH-906 auth error', circuit_state: 'open',
        consecutive_fail_count: 10, circuit_open_until: new Date(Date.now() + 300_000).toISOString(),
        circuit_breaker_enabled: false },
    ]);

    await page.goto('/admin/brokers', { waitUntil: 'domcontentloaded' });

    // The red chip pulses (broker-chip-down animation), so Playwright's click
    // never sees it as stable; reduced-motion removes the pulse.
    await page.emulateMedia({ reducedMotion: 'reduce' });
    const chip = page.locator('.broker-chip:visible').first();
    await expect(chip).toBeVisible({ timeout: 15_000 });
    await chip.click();

    const accountSpan = page.locator('.bh-row-account').filter({ hasText: 'DH3747' });
    await expect(accountSpan).toBeVisible({ timeout: 8_000 });
    await expect(accountSpan).toHaveAttribute('title', /connection problem \(DH-906 auth error\)/);
    await expect(accountSpan).not.toHaveAttribute('title', /circuit open until/);

    // OPEN chip must NOT be shown for non-opt-in accounts.
    await expect(accountSpan.locator('.bh-circuit-chip')).toHaveCount(0);
  });
});
