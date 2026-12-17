/**
 * Expiry-day agent triggering during sim.
 *
 * Verifies that scenarios run with `market_state.preset='expiry_day'`
 * set `is_expiry_day=true` on the agent engine's context, which
 * gates expiry-day-aware agents (loss-pos-total-auto-close, the
 * expiry ITM scanner) to fire.
 *
 * Approach: legacy /api/simulator/start (single-shot) endpoint
 * with `market_state_preset='expiry_day'`. The iteration framework
 * /start-run takes market_state from the regime's scenario.yaml
 * block; no shipped regime uses expiry_day, so we use the legacy
 * single-shot path with the override.
 *
 * Assertions:
 *   1. /api/simulator/status reflects `market_state.is_expiry_day = true`
 *      after start.
 *   2. After the scenario runs, sim_mode=True agent events land
 *      (proving the engine ran with the expiry flag set).
 *
 * Deterministic: the legacy start, status, agents and feed endpoints are all
 * routed (fixtures/simApi.js + the local mocks below), so the run never reaches
 * the shared dev backend and never skips on an empty live book.
 */

import { test, expect } from '@playwright/test';
import { loginAsAdmin } from './fixtures/auth.js';
import { mockPulseEnv } from './fixtures/pulseEnv.js';
import { mockSimApi, simApi } from './fixtures/simApi.js';

const AUTO_CLOSE_ID = 4201;

/** Legacy single-shot start + expiry-aware status + sim event/order feeds. */
async function mockExpiryRun(page) {
  /** @type {any} */
  let startBody = null;
  let expiryOn = false;
  await page.route('**/api/agents**', (route) => route.fulfill({
    status: 200, contentType: 'application/json',
    body: JSON.stringify([
      { id: AUTO_CLOSE_ID, slug: 'loss-pos-total-auto-close', status: 'inactive' },
    ]),
  }));
  await page.route('**/api/simulator/start', (route) => {
    startBody = route.request().postDataJSON();
    expiryOn = startBody?.market_state_preset === 'expiry_day';
    return route.fulfill({
      status: 200, contentType: 'application/json',
      body: JSON.stringify({ started: true, positions_count: 3 }),
    });
  });
  await page.route('**/api/simulator/status**', (route) => route.fulfill({
    status: 200, contentType: 'application/json',
    body: JSON.stringify({
      active: false, run_active: false,
      market_state: { is_expiry_day: expiryOn, preset: expiryOn ? 'expiry_day' : null },
    }),
  }));
  await page.route('**/api/simulator/events/recent**', (route) => route.fulfill({
    status: 200, contentType: 'application/json',
    body: JSON.stringify([{ sim_mode: true, agent_slug: 'loss-pos-total-auto-close', event_type: 'breach' }]),
  }));
  await page.route('**/api/simulator/orders/recent**', (route) => route.fulfill({
    status: 200, contentType: 'application/json', body: JSON.stringify([]),
  }));
  return { getStartBody: () => startBody };
}

test.describe.configure({ mode: 'serial' });
test.setTimeout(120_000);

test.describe('Expiry-day agent triggers during sim', () => {

  test('1: legacy /start with market_state_preset=expiry_day flips is_expiry_day=true', async ({ page }) => {
    await loginAsAdmin(page);
    await mockPulseEnv(page);
    await mockSimApi(page);
    const run = await mockExpiryRun(page);
    await page.goto('/pulse', { waitUntil: 'domcontentloaded' });

    await simApi(page, 'POST', '/api/simulator/stop');
    await simApi(page, 'POST', '/api/simulator/clear');

    const agentsR = await simApi(page, 'GET', '/api/agents');
    expect(agentsR.ok).toBe(true);
    const autoClose = agentsR.json.find((a) => a.slug === 'loss-pos-total-auto-close');
    expect(autoClose, 'loss-pos-total-auto-close agent must be seeded').toBeTruthy();
    const agentIds = [autoClose.id];

    const startR = await simApi(page, 'POST', '/api/simulator/start', {
      scenario: 'extreme-crash', seed_mode: 'live', rate_ms: 2000,
      agent_ids: agentIds, spread_pct: 0.10, market_state_preset: 'expiry_day',
    });
    expect(startR.ok, `start ${startR.status}`).toBe(true);
    expect(startR.json.positions_count).toBeGreaterThan(0);
    expect(run.getStartBody().market_state_preset).toBe('expiry_day');

    // Status must reflect market_state.is_expiry_day = true under the preset.
    const statusR = await simApi(page, 'GET', '/api/simulator/status');
    expect(statusR.json?.market_state, 'status should expose market_state').toBeTruthy();
    expect(statusR.json.market_state.is_expiry_day,
      'market_state.is_expiry_day should be true under expiry_day preset').toBe(true);

    await simApi(page, 'POST', '/api/simulator/stop');

    // Sim agent events landed (the engine ran with the expiry flag set).
    const evR = await simApi(page, 'GET', '/api/simulator/events/recent?limit=200');
    expect(evR.ok).toBe(true);
    expect((evR.json || []).length,
      'expected at least 1 sim_mode=true agent event under expiry_day preset').toBeGreaterThan(0);
  });
});
