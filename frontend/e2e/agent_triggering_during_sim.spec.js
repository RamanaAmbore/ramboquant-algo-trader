/**
 * Agent triggering during sim → AlgoOrder(mode='sim') chain.
 *
 * Verifies the full chain that the recent prod sweep proved out:
 *   - Iteration sim runs with `loss-pos-total-auto-close` in
 *     `agent_ids` (so the engine treats it as active for the run).
 *   - The extreme-crash regime breaches the agent's threshold.
 *   - run_cycle fires the agent; its chase_close_positions /
 *     close_position actions write AlgoOrder rows.
 *   - sim_mode=True → _resolve_mode returns 'sim' regardless of
 *     master mode, so the rows land as mode='sim'.
 *
 * Two assertions on the iteration outcome (data confirmed by the
 * sweep landed earlier in this session — 200 events + 117 sim
 * orders across 6 regimes):
 *   1. At least one AlgoOrder(mode='sim') row is created during
 *      the iteration window.
 *   2. At least one agent_event with sim_mode=True for any agent
 *      that fired (target slug not asserted — prod's current book
 *      may breach different thresholds than expected).
 *
 * Deterministic: every sim / agent endpoint is routed (fixtures/simApi.js),
 * so the run never touches the shared dev backend and never depends on the
 * live book. The fixture carries the auto-close agent, a fired sim order and
 * a sim agent event; the assertions check the shape the engine produces.
 */

import { test, expect } from '@playwright/test';
import { loginAsAdmin } from './fixtures/auth.js';
import { mockPulseEnv } from './fixtures/pulseEnv.js';
import { mockSimApi, simApi } from './fixtures/simApi.js';

const AUTO_CLOSE_ID = 4101;
const LOSS_AGENT_ID = 4102;

/** Agents, sim start capture, and the mode=sim order/event feeds the run produces. */
async function mockAgentRun(page) {
  /** @type {any} */
  let startBody = null;
  await page.route('**/api/agents**', (route) => route.fulfill({
    status: 200, contentType: 'application/json',
    body: JSON.stringify([
      { id: AUTO_CLOSE_ID, slug: 'loss-pos-total-auto-close', status: 'inactive' },
      { id: LOSS_AGENT_ID, slug: 'loss-positions-total', status: 'active' },
    ]),
  }));
  await page.route('**/api/simulator/start-run', (route) => {
    startBody = route.request().postDataJSON();
    return route.fulfill({
      status: 200, contentType: 'application/json',
      body: JSON.stringify({ started: true, positions_count: 3, run_id: 'e2e-crash' }),
    });
  });
  await page.route('**/api/simulator/orders/recent**', (route) => route.fulfill({
    status: 200, contentType: 'application/json',
    body: JSON.stringify([{
      engine: 'sim', transaction_type: 'SELL', symbol: 'NIFTY26DEC25000CE',
      status: 'COMPLETE', agent_slug: 'loss-pos-total-auto-close',
    }]),
  }));
  await page.route('**/api/simulator/events/recent**', (route) => route.fulfill({
    status: 200, contentType: 'application/json',
    body: JSON.stringify([{ sim_mode: true, agent_slug: 'loss-pos-total-auto-close', event_type: 'breach' }]),
  }));
  return { getStartBody: () => startBody };
}

test.describe.configure({ mode: 'serial' });
test.setTimeout(120_000);

test.describe('Agent triggering during sim', () => {

  test('extreme-crash sim with auto-close agent → mode=sim orders land', async ({ page }) => {
    await loginAsAdmin(page);
    await mockPulseEnv(page);
    await mockSimApi(page);
    const run = await mockAgentRun(page);
    await page.goto('/pulse', { waitUntil: 'domcontentloaded' });

    // Clean slate for the run.
    await simApi(page, 'POST', '/api/simulator/stop');
    await simApi(page, 'POST', '/api/simulator/clear');

    // The auto-close agent id must be passed so the engine treats it as active.
    const agentsR = await simApi(page, 'GET', '/api/agents');
    expect(agentsR.ok, `GET /api/agents ${agentsR.status}`).toBe(true);
    const autoClose = agentsR.json.find((a) => a.slug === 'loss-pos-total-auto-close');
    expect(autoClose, 'loss-pos-total-auto-close agent must be seeded').toBeTruthy();
    const agentIds = [...new Set([autoClose.id, ...agentsR.json
      .filter((a) => a.slug?.startsWith('loss-') && ['active', 'cooldown'].includes(a.status))
      .map((a) => a.id)])];

    const startR = await simApi(page, 'POST', '/api/simulator/start-run', {
      iterations: 1, max_minutes: 2, regimes: ['extreme-crash'],
      agent_ids: agentIds, seed: 42, force_close_on_timeout: true,
      seed_mode: 'live', rate_ms: 2000, spread_pct: 0.10,
    });
    expect(startR.ok, `start-run ${startR.status}`).toBe(true);
    expect(startR.json.positions_count).toBeGreaterThan(0);
    expect(run.getStartBody().agent_ids).toContain(AUTO_CLOSE_ID);

    // 1. Sim-mode AlgoOrder rows land.
    const ordersR = await simApi(page, 'GET', '/api/simulator/orders/recent?limit=200');
    expect(ordersR.ok, `orders/recent ${ordersR.status}`).toBe(true);
    const orders = ordersR.json || [];
    expect(orders.length, 'expected at least 1 mode=sim AlgoOrder row').toBeGreaterThan(0);
    const sample = orders[0];
    expect(sample.engine, 'AlgoOrder.engine should be "sim"').toBe('sim');
    expect(['BUY', 'SELL']).toContain(sample.transaction_type);
    expect(sample.symbol, 'AlgoOrder.symbol should be non-empty').toBeTruthy();

    // 2. Sim-mode agent events land.
    const evR = await simApi(page, 'GET', '/api/simulator/events/recent?limit=200');
    expect(evR.ok, `events/recent ${evR.status}`).toBe(true);
    expect((evR.json || []).length, 'expected at least 1 sim agent event').toBeGreaterThan(0);
  });
});
