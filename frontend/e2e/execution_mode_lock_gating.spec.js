/**
 * execution_mode_lock_gating.spec.js — iteration 3 execution-mode fixes.
 *
 * Three independent frontend changes to `frontend/src/routes/(algo)/+layout.svelte`,
 * all driven by `GET /api/admin/execution/mode`'s new `can_toggle_live_lock`
 * field (mirrors the backend's designated-only LOCK/UNLOCK enforcement —
 * see `.claude/PLAN.md` §1-2):
 *
 *   (a) The standalone LOCK (ex-HALT) toggle button, and the mode dropdown's
 *       'live' entry on prod, render ONLY for a `can_toggle_live_lock: true`
 *       session. A `false` session (e.g. admin) sees the read-only mode
 *       badge but never the toggle button, and the dropdown's 'live' entry
 *       is filtered out on prod.
 *   (b) The mode badge/button display "LOCK", never "HALT", while the
 *       underlying `$executionMode` value and `data-mode="halt"` attribute
 *       stay byte-identical (display-only rename, `displayModeLabel()`).
 *   (c) The mode badge carries a `mode-badge-degraded` warning class
 *       whenever broker connectivity (`brokerChipState()`) isn't the
 *       healthy 'ok' state — a visual LINK to the separate broker-chip
 *       pill, never a merge of the two independent signals.
 *
 * All of `GET`/`POST /api/admin/execution/mode`, `GET /api/charts/paper-status`
 * (`paperStatus.branch` — the dropdown's own prod check, same convention
 * `admin_global_switches_panel.spec.js`/`dev_order_mutation_lockdown.spec.js`
 * already use to force branch deterministically), `GET /api/admin/brokers`
 * and `GET /api/admin/broker-health` are mocked at the network boundary
 * (same convention `halt_kill_switch.spec.js` already established for the
 * execution-mode endpoint) — never a real backend flag flip, never real
 * prod.
 */

import { test, expect } from '@playwright/test';
import { loginAsAdmin } from './fixtures/auth.js';

/** Forces `paperStatus.branch` to 'main' — the prod check the dropdown's
 *  'live'-entry gate reads (`paperStatus?.branch === 'main'`). */
function mockProdBranch(/** @type {import('@playwright/test').Page} */ page) {
  page.route('**/api/charts/paper-status', async (route) => {
    await route.fulfill({
      status: 200, contentType: 'application/json',
      body: JSON.stringify({ enabled: false, open_order_count: 0, branch: 'main' }),
    });
  });
}

test.use({ projects: ['chromium-desktop'] });

const TIMEOUT = 20_000;

/**
 * Mocks GET/POST /api/admin/execution/mode on a prod (branch:'main')
 * response shape. `canToggleLiveLock` drives the new `can_toggle_live_lock`
 * field; `mode` seeds the initial state.
 */
function mockExecutionMode(
  /** @type {import('@playwright/test').Page} */ page,
  { mode = 'live', canToggleLiveLock = true } = {}
) {
  const state = { mode, halt_live_trading: mode === 'halt' };
  /** @type {{ body: any }} — last POST body, null until one is sent */
  const posted = { body: null };
  const allowed_modes = ['live', 'halt'];

  page.route('**/api/admin/execution/mode', async (route) => {
    const req = route.request();
    if (req.method() === 'GET') {
      await route.fulfill({
        status: 200, contentType: 'application/json',
        body: JSON.stringify({
          mode: state.mode, branch: 'main', allowed_modes,
          halt_live_trading: state.halt_live_trading,
          can_toggle_live_lock: canToggleLiveLock,
        }),
      });
      return;
    }
    const body = req.postDataJSON();
    posted.body = body;
    if (body?.mode === 'halt') {
      state.mode = 'halt';
      state.halt_live_trading = true;
    } else if (body?.mode === 'live') {
      state.mode = 'live';
      state.halt_live_trading = false;
    }
    await route.fulfill({
      status: 200, contentType: 'application/json',
      body: JSON.stringify({
        mode: state.mode, branch: 'main', allowed_modes,
        halt_live_trading: state.halt_live_trading,
        can_toggle_live_lock: canToggleLiveLock,
      }),
    });
  });
  return posted;
}

/** The visible merged pill for a mode (desktop or mobile instance). */
function pill(/** @type {import('@playwright/test').Page} */ page, /** @type {string} */ mode) {
  return page.locator(`button.mode-trigger[data-mode="${mode}"]:visible`).first();
}

function confirmDialog(/** @type {import('@playwright/test').Page} */ page) {
  return page.locator('[role="dialog"][aria-label="Confirm action"]').first();
}

/**
 * Mocks `/api/admin/brokers` (feeds `connStatus`) and
 * `/api/admin/broker-health` (feeds `brokerHealthStore`) so the mode
 * badge's connectivity-degraded link can be exercised deterministically.
 * `allHealthy=false` seeds one account in 'amber' state, so
 * `brokerChipState()` resolves to 'partial' (not 'ok'). `tickerIdle`
 * (default false) seeds `ticker_idle` — a calendar-confirmed-closed
 * ticker, which must NEVER read as degraded even though it isn't 'ok'.
 */
function mockBrokerConnectivity(
  /** @type {import('@playwright/test').Page} */ page,
  { allHealthy, tickerIdle = false }
) {
  const accountState = allHealthy ? 'green' : 'amber';
  page.route('**/api/admin/brokers', async (route) => {
    await route.fulfill({
      status: 200, contentType: 'application/json',
      body: JSON.stringify([
        { account: 'ZG0790', loaded: true },
      ]),
    });
  });
  page.route('**/api/admin/broker-health', async (route) => {
    await route.fulfill({
      status: 200, contentType: 'application/json',
      body: JSON.stringify({
        accounts: [
          { account: 'ZG0790', broker: 'kite', state: accountState, reason: '', last_good_at: null, last_check_at: null },
        ],
        ticker_idle: tickerIdle, ticker_idle_reason: tickerIdle ? 'market calendar confirms closed' : '',
      }),
    });
  });
}

async function waitForModeBadge(/** @type {import('@playwright/test').Page} */ page, /** @type {string} */ mode) {
  await expect(page.locator(`button.mode-trigger[data-mode="${mode}"]:visible`).first())
    .toBeVisible({ timeout: TIMEOUT });
}

test.describe('Execution-mode LOCK gating (iteration 3) — can_toggle_live_lock', () => {
  test.beforeEach(async ({ page }) => {
    await loginAsAdmin(page);
    // Deterministic prod branch for every test in this file — the
    // dropdown's 'live'-entry gate reads `paperStatus?.branch === 'main'`,
    // a SEPARATE fetch (/api/charts/paper-status) from the execution-mode
    // mock's own `branch` field, which only feeds `modeBranch`.
    mockProdBranch(page);
  });

  test('(a) a can_toggle_live_lock:true session gets a direct-toggle pill on prod: LIVE click opens the LOCK confirm, no dropdown', async ({ page }) => {
    const posted = mockExecutionMode(page, { mode: 'live', canToggleLiveLock: true });
    await page.goto('/dashboard');
    await waitForModeBadge(page, 'live');

    const p = pill(page, 'live');
    await expect(p).toHaveAttribute('data-pill-action', 'toggle');
    await expect(p.locator('.mode-trigger-caret')).toHaveCount(0);
    await expect(p).toBeEnabled();

    await p.click();
    await expect(confirmDialog(page)).toContainText('Halt all live agent actions?', { timeout: TIMEOUT });
    await expect(page.locator('ul.mode-combo-dropdown')).toHaveCount(0);
    expect(posted.body).toBeNull();
    await confirmDialog(page).locator('.cm-cancel, button:has-text("Cancel")').first().click();
  });

  test('(a) a can_toggle_live_lock:true session on LOCK: click opens the LIVE confirm, no dropdown', async ({ page }) => {
    const posted = mockExecutionMode(page, { mode: 'halt', canToggleLiveLock: true });
    await page.goto('/dashboard');
    await waitForModeBadge(page, 'halt');

    const p = pill(page, 'halt');
    await expect(p).toHaveAttribute('data-pill-action', 'toggle');
    await expect(p.locator('.mode-trigger-caret')).toHaveCount(0);

    await p.click();
    await expect(confirmDialog(page)).toContainText('Switch to LIVE mode?', { timeout: TIMEOUT });
    await expect(page.locator('ul.mode-combo-dropdown')).toHaveCount(0);
    expect(posted.body).toBeNull();
    await confirmDialog(page).locator('.cm-cancel, button:has-text("Cancel")').first().click();
  });

  test('(a) a can_toggle_live_lock:false session (e.g. admin) gets an inert pill on prod: no caret, click is a no-op', async ({ page }) => {
    const posted = mockExecutionMode(page, { mode: 'live', canToggleLiveLock: false });
    await page.goto('/dashboard');
    await waitForModeBadge(page, 'live');

    // Read-only pill: no LOCK toggle, no dropdown entry on prod.
    const p = pill(page, 'live');
    await expect(p).toHaveAttribute('data-pill-action', 'none');
    await expect(p).not.toHaveAttribute('aria-haspopup', 'listbox');
    await expect(p.locator('.mode-trigger-caret')).toHaveCount(0);
    await expect(page.locator('button.algo-halt-toggle')).toHaveCount(0);

    await p.click();
    await expect(confirmDialog(page)).toHaveCount(0);
    await expect(page.locator('ul.mode-combo-dropdown')).toHaveCount(0);
    expect(posted.body).toBeNull();
  });

  test('(a) exactly one mode pill is visible per viewport — no second LOCK/LIVE/HALT control', async ({ page }) => {
    mockExecutionMode(page, { mode: 'halt', canToggleLiveLock: true });
    await page.goto('/dashboard');
    await waitForModeBadge(page, 'halt');

    // Desktop viewport (the file's chromium-desktop project, 1400x900).
    await expect(page.locator('button.mode-trigger:visible')).toHaveCount(1);
    await expect(page.locator('button:visible').filter({ hasText: /^\s*(LOCK|HALT|LIVE)\s*$/ })).toHaveCount(1);
    await expect(page.locator('button.algo-halt-toggle')).toHaveCount(0);
  });

  test('(a) exactly one mode pill is visible on a mobile-portrait viewport too', async ({ page }) => {
    await page.setViewportSize({ width: 360, height: 800 });
    mockExecutionMode(page, { mode: 'halt', canToggleLiveLock: true });
    await page.goto('/dashboard');
    await waitForModeBadge(page, 'halt');

    await expect(page.locator('button.mode-trigger:visible')).toHaveCount(1);
    await expect(page.locator('button:visible').filter({ hasText: /^\s*(LOCK|HALT|LIVE)\s*$/ })).toHaveCount(1);
    await expect(page.locator('button.algo-halt-toggle')).toHaveCount(0);
  });

  test('(b) mode pill shows "LOCK" text while halted, never "HALT" — underlying data-mode stays "halt"', async ({ page }) => {
    mockExecutionMode(page, { mode: 'halt', canToggleLiveLock: true });
    await page.goto('/dashboard');
    await waitForModeBadge(page, 'halt');

    const badge = pill(page, 'halt');
    await expect(badge).toHaveText(/LOCK/);
    await expect(badge).not.toHaveText(/HALT/);
    await expect(badge).toHaveAttribute('data-mode', 'halt');
  });

  test('(c) mode badge carries mode-badge-degraded when broker connectivity is not fully healthy', async ({ page }) => {
    mockExecutionMode(page, { mode: 'live', canToggleLiveLock: true });
    mockBrokerConnectivity(page, { allHealthy: false });
    await page.goto('/dashboard');
    await waitForModeBadge(page, 'live');

    // Broker chip itself must reflect the degraded state (sanity check
    // this test's own mock took effect before asserting the link).
    const brokerChip = page.locator('button.broker-chip:visible').first();
    await expect(brokerChip).toBeVisible({ timeout: TIMEOUT });
    await expect(brokerChip).toHaveClass(/broker-chip-partial/, { timeout: TIMEOUT });

    const badge = page.locator('button.mode-trigger[data-mode="live"]:visible').first();
    await expect(badge).toHaveClass(/mode-badge-degraded/, { timeout: TIMEOUT });
  });

  test('(c) mode badge has no mode-badge-degraded class when broker connectivity is fully healthy', async ({ page }) => {
    mockExecutionMode(page, { mode: 'live', canToggleLiveLock: true });
    mockBrokerConnectivity(page, { allHealthy: true });
    await page.goto('/dashboard');
    await waitForModeBadge(page, 'live');

    const brokerChip = page.locator('button.broker-chip:visible').first();
    await expect(brokerChip).toBeVisible({ timeout: TIMEOUT });
    await expect(brokerChip).toHaveClass(/broker-chip-ok/, { timeout: TIMEOUT });

    const badge = page.locator('button.mode-trigger[data-mode="live"]:visible').first();
    await expect(badge).not.toHaveClass(/mode-badge-degraded/);
  });

  test('(c) a calendar-idle ticker (market closed, by design) never reads as degraded', async ({ page }) => {
    // Deliberate deviation from the literal "not the healthy/green
    // state" wording — 'idle' is NOT 'ok' but it is also NOT a failure
    // (brokerHealthState.js's own docstring: "it is not a failure
    // signal"). Flagging it here would turn the mode badge amber every
    // single evening/weekend/holiday, which is the exact kind of false
    // alarm this feature exists to avoid for a GENUINE problem.
    mockExecutionMode(page, { mode: 'live', canToggleLiveLock: true });
    mockBrokerConnectivity(page, { allHealthy: true, tickerIdle: true });
    await page.goto('/dashboard');
    await waitForModeBadge(page, 'live');

    const brokerChip = page.locator('button.broker-chip:visible').first();
    await expect(brokerChip).toBeVisible({ timeout: TIMEOUT });
    await expect(brokerChip).toHaveClass(/broker-chip-idle/, { timeout: TIMEOUT });

    const badge = page.locator('button.mode-trigger[data-mode="live"]:visible').first();
    await expect(badge).not.toHaveClass(/mode-badge-degraded/);
  });
});
