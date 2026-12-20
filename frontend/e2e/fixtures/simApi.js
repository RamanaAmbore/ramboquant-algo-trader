/**
 * Deterministic simulator API for sim specs.
 *
 * Why browser-side: Playwright's `page.route` only intercepts requests the
 * browser makes. `page.request` (APIRequestContext) bypasses routes entirely
 * and hits the live shared dev backend — that is where the 409 "sim session
 * owned" collisions came from. So sim specs call the API through `simApi()`,
 * which runs `fetch` inside the page; every call is then routed here.
 *
 * State machine (per page): stopped -> start-run -> running (one poll) -> done.
 * The iteration row appears only after a run, matching the real backend.
 */

export const SIM_REGIMES = [
  { slug: 'normal', label: 'Normal' },
  { slug: 'iv-crush', label: 'IV crush' },
];

export const SIM_ITERATION = {
  slug: 'iter-e2e-0001',
  id: 1,
  end_reason: 'max_minutes',
  regime: 'normal',
  created_at: '2026-12-17T09:30:00+05:30',
  summary: { total_fees: 123.45, total_pnl: 980.5, trades: 4 },
};

/**
 * Browser-side API call (goes through page.route).
 * @param {import('@playwright/test').Page} page
 * @param {'GET'|'POST'} method
 * @param {string} path
 * @param {any} [body]
 * @returns {Promise<{ok: boolean, status: number, json: any}>}
 */
export async function simApi(page, method, path, body) {
  return page.evaluate(async ({ method, path, body }) => {
    const tok = sessionStorage.getItem('ramboq_token');
    const headers = { 'Content-Type': 'application/json' };
    if (tok) headers.Authorization = `Bearer ${tok}`;
    const r = await fetch(path, {
      method,
      headers,
      body: body === undefined ? undefined : JSON.stringify(body),
    });
    const text = await r.text();
    let json = null;
    try { json = JSON.parse(text); } catch { /* non-JSON body */ }
    return { ok: r.ok, status: r.status, json };
  }, { method, path, body });
}

/**
 * Route every simulator / execution-mode endpoint the sim specs touch.
 * @param {import('@playwright/test').Page} page
 * @param {{ branch?: string, allowedModes?: string[], positionsCount?: number }} [opts]
 */
export async function mockSimApi(page, opts = {}) {
  const branch = opts.branch ?? 'dev';
  const allowedModes = opts.allowedModes ?? ['paper'];
  const positionsCount = opts.positionsCount ?? 3;
  // One prior iteration is always on file, so the past-sims grid renders.
  const state = { running: false, polls: 0, iterations: [SIM_ITERATION] };

  const json = (route, status, body) => route.fulfill({
    status, contentType: 'application/json', body: JSON.stringify(body),
  });

  await page.route('**/api/admin/execution/mode**', (route) => json(route, 200, {
    mode: 'paper', branch, allowed_modes: allowedModes, live_locked: true,
  }));

  await page.route('**/api/simulator/defaults**', (route) => json(route, 200, {
    available_regimes: SIM_REGIMES,
    available_accounts: [{ account: 'ZG0790', label: 'ZG0790' }],
    available_inputs: ['positions'],
    correlation_betas: {
      NIFTY: [{ to: 'BANKNIFTY', beta: 1.3 }, { to: 'FINNIFTY', beta: 1.1 }],
    },
  }));

  await page.route('**/api/simulator/status**', (route) => {
    let active = false;
    if (state.running) {
      // First poll after start reports active, the next one reports finished.
      state.polls += 1;
      active = state.polls <= 1;
      if (!active) state.running = false;
    }
    return json(route, 200, {
      active, run_active: active, iteration_index: active ? 1 : 0,
      iterations_total: 1, enabled: true,
    });
  });

  await page.route('**/api/simulator/start-run', (route) => {
    state.running = true;
    state.polls = 0;
    state.iterations = [SIM_ITERATION];
    return json(route, 200, { started: true, positions_count: positionsCount, run_id: 'e2e-run' });
  });

  await page.route('**/api/simulator/stop', (route) => json(route, 200, { stopped: true }));
  await page.route('**/api/simulator/clear', (route) => json(route, 200, { cleared: true }));

  await page.route('**/api/simulator/iterations**', (route) => {
    const path = new URL(route.request().url()).pathname;
    if (/\/iterations\/[^/]+$/.test(path)) {
      return json(route, 200, { ...SIM_ITERATION, detail: { legs: [] } });
    }
    return json(route, 200, state.iterations);
  });
  // Recent events / orders / ticks feeds the panel reads on mount.
  await page.route('**/api/simulator/events/recent**', (route) => json(route, 200, []));
  await page.route('**/api/simulator/orders/recent**', (route) => json(route, 200, []));
  await page.route('**/api/simulator/ticks/recent**', (route) => json(route, 200, []));
}
