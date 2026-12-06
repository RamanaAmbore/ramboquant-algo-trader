/**
 * sim_replay_force_takeover_conflict.spec.js
 *
 * Sprint 14 (frontend half) — when POST /api/simulator/start or
 * POST /api/replay/start is refused with HTTP 409 (another non-live
 * session already owns the sandbox — a separate, parallel backend
 * change), the operator must see the REAL 409 detail text inline and
 * get a discoverable way to retry with `force: true` (admin takeover).
 *
 * Coverage:
 *   1. Simulator — a 409 shows the real backend detail text (not a
 *      generic/truncated string) in a dedicated "Session conflict"
 *      banner, distinct from the existing StaleBanner error path.
 *   2. Simulator — checking the "Force takeover" checkbox and
 *      resubmitting Start sends `force: true` in the request body.
 *   3. Simulator — a non-409 error (e.g. 500) still renders the OLD
 *      generic StaleBanner error path, unchanged (regression guard —
 *      the 409 branch must never swallow/alter any other status).
 *   4. Replay — mirrors #1 and #2 for the Backtest tab's Start button.
 *
 * Runs against a live backend via the Vite dev proxy (frontend/vite.config.js
 * proxies /api → https://dev.ramboq.com), same style as backtest_form.spec.js
 * and sim_run_end_to_end.spec.js. Only the two POST endpoints under test
 * (and /api/simulator/status, /api/replay/status, for deterministic button
 * enablement regardless of any other session's real live state) are
 * route-mocked; every other call (scenarios, agents, defaults, instruments,
 * etc.) hits the real dev server, matching this suite's existing convention.
 */

import { test, expect } from '@playwright/test';

// ── auth (cached token — same pattern as backtest_form.spec.js) ─────────────
const _AUTH_USER = process.env.PLAYWRIGHT_USER || 'rambo';
const _AUTH_PASS = process.env.PLAYWRIGHT_PASS || 'admin1234';
let _cachedToken = process.env.PLAYWRIGHT_AUTH_TOKEN || null;

async function authOnce(page) {
  if (!_cachedToken) {
    let tok = null;
    for (const delay of [0, 20_000, 65_000]) {
      if (delay) await new Promise((r) => setTimeout(r, delay));
      const resp = await page.request.post('/api/auth/login', {
        data: { username: _AUTH_USER, password: _AUTH_PASS },
      });
      if (resp.ok()) {
        tok = (await resp.json()).access_token;
        break;
      }
      if (resp.status() !== 429) {
        throw new Error(`authOnce: /api/auth/login returned ${resp.status()}`);
      }
    }
    if (!tok) {
      test.skip(true, 'rate-limited — run in isolation or pass PLAYWRIGHT_AUTH_TOKEN');
      return;
    }
    _cachedToken = tok;
  }
  await page.goto('/');
  await page.evaluate((tok) => {
    sessionStorage.setItem('ramboq_token', tok);
    sessionStorage.setItem('ramboq_user', JSON.stringify({
      user_id: 'rambo', username: 'rambo', role: 'admin', display_name: 'rambo',
    }));
  }, _cachedToken);
  await page.context().setExtraHTTPHeaders({ Authorization: `Bearer ${_cachedToken}` });
}

const CONFLICT_DETAIL =
  'sim session owned by alice since 2026-12-05T09:14:32+05:30; stop it or pass force=true (admin/designated)';

/** Deterministic status — never depends on any other real session's
 *  live state on the shared dev sandbox. */
async function mockStatusAlwaysIdle(page, path) {
  await page.route(`**${path}`, (route) => {
    if (route.request().method() !== 'GET') return route.fallback();
    route.fulfill({
      status: 200, contentType: 'application/json',
      body: JSON.stringify({ active: false, enabled: true }),
    });
  });
}

test.describe('/admin/execution — 409 session-conflict force-takeover', () => {

  test('Simulator: 409 shows real detail, force checkbox resends force=true, non-409 unchanged', async ({ page }) => {
    await authOnce(page);
    await mockStatusAlwaysIdle(page, '/api/simulator/status');

    /** @type {any[]} */
    const startCalls = [];
    await page.route('**/api/simulator/start', async (route) => {
      const body = route.request().postDataJSON();
      startCalls.push(body);
      if (startCalls.length === 1) {
        // First attempt (force=false) — simulate the sandbox already
        // owned by another operator's session.
        await route.fulfill({
          status: 409, contentType: 'application/json',
          body: JSON.stringify({ detail: CONFLICT_DETAIL }),
        });
      } else {
        await route.fulfill({
          status: 200, contentType: 'application/json',
          body: JSON.stringify({
            active: true, scenario: 'base', seed_mode: 'scripted', rate_ms: 2000,
            tick_index: 0, total_ticks: 10, positions_every_n_ticks: 1,
          }),
        });
      }
    });

    await page.goto('/admin/execution?tab=sim');
    await page.waitForLoadState('domcontentloaded');
    await expect(page.getByRole('tab', { name: 'Scenario', selected: true })).toBeVisible({ timeout: 15_000 });

    const startBtn = page.locator('button.sim-btn-primary');
    await expect(startBtn).toBeVisible({ timeout: 15_000 });
    await expect(startBtn).toBeEnabled({ timeout: 10_000 });

    // 1st click — no force checked yet → 409.
    await startBtn.click();
    await expect.poll(() => startCalls.length, { timeout: 10_000 }).toBeGreaterThanOrEqual(1);
    expect(startCalls[0].force).toBe(false);

    // Real backend detail text is visible verbatim (untruncated —
    // `e.message` alone is clamped to ~35 chars, so this proves the
    // UI is reading e.fullMessage/e.detail, not the clamped string).
    const conflictBanner = page.locator('text=Session conflict');
    await expect(conflictBanner).toBeVisible({ timeout: 10_000 });
    await expect(page.locator('body')).toContainText(CONFLICT_DETAIL);

    // The generic StaleBanner error path must NOT also be showing —
    // the 409 branch routes exclusively into the conflict banner.
    await expect(page.locator('.stale-banner')).toHaveCount(0);

    // Discoverability: a force checkbox exists near Start, and is
    // the mechanism the retry button above uses too.
    const forceCb = page.locator('input.sim-force-cb');
    await expect(forceCb).toBeVisible();
    await expect(forceCb).not.toBeChecked();
    await forceCb.check();
    await expect(forceCb).toBeChecked();

    // 2nd click — force=true now — resolves the conflict.
    await startBtn.click();
    await expect.poll(() => startCalls.length, { timeout: 10_000 }).toBeGreaterThanOrEqual(2);
    expect(startCalls[1].force).toBe(true);

    // Conflict banner clears and the checkbox resets (one-shot override).
    await expect(conflictBanner).not.toBeVisible({ timeout: 10_000 });
    await expect(forceCb).not.toBeChecked();
  });

  test('Simulator: non-409 error still shows the old generic error banner (regression)', async ({ page }) => {
    await authOnce(page);
    await mockStatusAlwaysIdle(page, '/api/simulator/status');

    await page.route('**/api/simulator/start', async (route) => {
      await route.fulfill({
        status: 500, contentType: 'application/json',
        body: JSON.stringify({ detail: 'Broker (Kite) is temporarily unavailable' }),
      });
    });

    await page.goto('/admin/execution?tab=sim');
    await page.waitForLoadState('domcontentloaded');
    await expect(page.getByRole('tab', { name: 'Scenario', selected: true })).toBeVisible({ timeout: 15_000 });

    const startBtn = page.locator('button.sim-btn-primary');
    await expect(startBtn).toBeVisible({ timeout: 15_000 });
    await expect(startBtn).toBeEnabled({ timeout: 10_000 });
    await startBtn.click();

    // Old generic error path renders; the NEW conflict banner must
    // never fire for a non-409 status.
    await expect(page.locator('.stale-banner')).toBeVisible({ timeout: 10_000 });
    await expect(page.locator('text=Session conflict')).toHaveCount(0);
  });

  test('Replay: 409 shows real detail, force checkbox resends force=true', async ({ page }) => {
    await authOnce(page);
    await mockStatusAlwaysIdle(page, '/api/replay/status');

    /** @type {any[]} */
    const startCalls = [];
    await page.route('**/api/replay/start', async (route) => {
      const body = route.request().postDataJSON();
      startCalls.push(body);
      if (startCalls.length === 1) {
        await route.fulfill({
          status: 409, contentType: 'application/json',
          body: JSON.stringify({ detail: CONFLICT_DETAIL.replace('sim session', 'replay session') }),
        });
      } else {
        await route.fulfill({ status: 200, contentType: 'application/json', body: '{}' });
      }
    });

    await page.goto('/admin/execution?tab=replay');
    await page.waitForLoadState('domcontentloaded');
    await expect(page.getByRole('tab', { name: 'Backtest', selected: true })).toBeVisible({ timeout: 15_000 });

    // Enable "Start Backtest" — requires at least one symbol + both dates.
    const btSymbols = page.locator('#bt-symbols');
    await expect(btSymbols).toBeVisible({ timeout: 10_000 });
    await btSymbols.click();
    const firstOpt = page.locator('.rbq-multi-panel .rbq-multi-option').first();
    await expect(firstOpt).toBeVisible({ timeout: 10_000 });
    await firstOpt.click();
    await btSymbols.click({ position: { x: 8, y: 8 } }); // close dropdown

    await page.locator('#bt-from').fill('2026-01-05');
    await page.locator('#bt-to').fill('2026-01-06');

    const startBtn = page.getByRole('button', { name: /start backtest/i });
    await expect(startBtn).toBeEnabled({ timeout: 10_000 });

    await startBtn.click();
    await expect.poll(() => startCalls.length, { timeout: 10_000 }).toBeGreaterThanOrEqual(1);
    expect(startCalls[0].force).toBe(false);

    const conflictBanner = page.locator('text=Session conflict');
    await expect(conflictBanner).toBeVisible({ timeout: 10_000 });
    await expect(page.locator('body')).toContainText('replay session owned by alice');

    const forceCb = page.locator('input.bt-force-cb');
    await expect(forceCb).toBeVisible();
    await forceCb.check();
    await startBtn.click();

    await expect.poll(() => startCalls.length, { timeout: 10_000 }).toBeGreaterThanOrEqual(2);
    expect(startCalls[1].force).toBe(true);
    await expect(conflictBanner).not.toBeVisible({ timeout: 10_000 });
  });
});
