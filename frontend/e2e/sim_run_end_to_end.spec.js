/**
 * Simulator end-to-end suite (post-Option B).
 *
 * Workflow under Option B:
 *   - Navbar dropdown carries persistent master toggles only
 *     (PAPER / LIVE on prod; PAPER on dev). SHADOW removed
 *     from the dropdown to prevent accidental master-toggle flips.
 *   - SIM and REPLAY are transient workspaces accessed via the
 *     "Execution" navbar link → tab strip on /admin/execution.
 *   - Mode chip in navbar reflects the persistent master OR an
 *     active sim/replay driver — read-only when the driver is
 *     running; pickable from the dropdown otherwise.
 *
 * Auth: API-cached login (one /api/auth/login call per process)
 * to stay under prod's 5/min rate limit.
 */

import { test, expect } from '@playwright/test';
import { loginAsAdmin } from './fixtures/auth.js';
import { mockPulseEnv } from './fixtures/pulseEnv.js';
import { mockSimApi, simApi } from './fixtures/simApi.js';

// Every sim call is routed (fixtures/simApi.js): the shared dev backend is never
// touched, so there are no 409 "sim session owned" collisions and no
// rate-limited login. Tests are serial because they share the sim state machine.

/** Cached-token login + market/book mocks + the deterministic sim API. */
async function setupSim(page, opts) {
  await loginAsAdmin(page);
  await mockPulseEnv(page);
  await mockSimApi(page, opts);
}

/** Navigate to the Simulator workspace via the Option B path. */
async function gotoSimWorkspace(page) {
  await page.goto('/admin/execution?tab=sim', { waitUntil: 'domcontentloaded' });
  // SimulatorPanel mounts when the Simulator tab is active.
  await expect(page.getByRole('tab', { name: 'Scenario', selected: true })).toBeVisible({ timeout: 8000 });
}

/** Poll the routed status endpoint until the predicate holds (no fixed sleeps). */
async function waitForStatus(page, predicate) {
  let last = null;
  await expect.poll(async () => {
    const r = await simApi(page, 'GET', '/api/simulator/status');
    if (r.ok) last = r.json;
    return last ? predicate(last) : false;
  }, { timeout: 30_000, intervals: [100, 250, 500] }).toBe(true);
  return last;
}

test.describe.configure({ mode: 'serial' });
test.setTimeout(120_000);

test.describe('Sim end-to-end — Option B workspace', () => {

  // 1. Login flows through the /signin form. The form is driven for real; the
  //    login and whoami responses are mocked so the redirect is deterministic.
  test('1: signin form drives /signin → /pulse', async ({ page }) => {
    await page.route('**/api/auth/login', (route) => route.fulfill({
      status: 200, contentType: 'application/json',
      body: JSON.stringify({
        access_token: 'e2e-signin-token', token_type: 'bearer', username: 'rambo',
        role: 'admin', display_name: 'rambo', must_change_password: false,
      }),
    }));
    await page.route('**/api/auth/whoami', (route) => route.fulfill({
      status: 200, contentType: 'application/json',
      body: JSON.stringify({ username: 'rambo', role: 'admin', caps: [] }),
    }));
    // Pages reached after the redirect read many endpoints; answer them with empty
    // bodies so the fake token never triggers the 401 sign-out path.
    await page.route('**/api/**', (route) => {
      if (route.request().method() !== 'GET') return route.fulfill({ status: 200, contentType: 'application/json', body: '{}' });
      return route.fulfill({ status: 200, contentType: 'application/json', body: '{}' });
    });

    await page.goto('/signin', { waitUntil: 'domcontentloaded' });
    const userI = page.locator('#s-user, input[name="username"]').first();
    const passI = page.locator('#s-pass, input[name="password"]').first();
    await expect(userI).toBeVisible({ timeout: 8000 });
    await userI.fill('rambo');
    await passI.fill('admin1234');
    await page.locator('button.btn-primary').first().click();

    await page.waitForURL(/\/pulse$/, { timeout: 15_000 });
    expect(page.url()).toMatch(/\/pulse$/);
  });

  // 2. Navbar dropdown shows ONLY persistent master modes.
  test('2: navbar dropdown shows only master-toggle modes (no SIM/REPLAY/SHADOW)', async ({ page }) => {
    await setupSim(page, { branch: 'dev', allowedModes: ['paper'] });
    await page.goto('/pulse', { waitUntil: 'domcontentloaded' });
    const modeR = await simApi(page, 'GET', '/api/admin/execution/mode');
    expect(modeR.ok).toBeTruthy();
    const md = modeR.json;
    const allowed = md.allowed_modes.map((m) => m.toLowerCase());
    expect(allowed).not.toContain('sim');
    expect(allowed).not.toContain('replay');
    expect(allowed).not.toContain('shadow');
    expect(allowed).toContain('paper');
    // LIVE is only ever offered on main; this fixture is the dev branch.
    expect(allowed).not.toContain('live');
  });

  // 3. Execution navbar link → /admin/execution → Simulator tab active.
  test('3: Execution navbar → Simulator tab is the default workspace', async ({ page }) => {
    await setupSim(page);
    await page.goto('/dashboard', { waitUntil: 'domcontentloaded' });
    // Nav label renamed Lab -> Sandbox (URL kept at /admin/execution).
    // Desktop shows the inline nav link; the phone viewport keeps it in the hamburger drawer.
    const isPhone = (page.viewportSize()?.width ?? 1400) < 768;
    if (isPhone) {
      await page.locator('.algo-hamburger').click();
      await page.locator('.algo-mobile-item', { hasText: 'Sandbox' }).first().click();
    } else {
      await page.locator('.algo-nav-btn', { hasText: 'Sandbox' }).first().click();
    }
    await expect(page).toHaveURL(/\/admin\/execution/, { timeout: 8000 });

    const simTab = page.getByRole('tab', { name: 'Scenario' });
    const replayTab = page.getByRole('tab', { name: 'Backtest' });
    await expect(simTab).toBeVisible();
    await expect(replayTab).toBeVisible();
    await expect(page.getByRole('tab', { name: 'Scenario', selected: true })).toBeVisible({ timeout: 4000 });
  });

  // 4. Switching to the Replay tab loads ReplayPanel + the explainer chip.
  test('4: Replay tab loads ReplayPanel + explainer chip', async ({ page }) => {
    await setupSim(page);
    await page.goto('/admin/execution', { waitUntil: 'domcontentloaded' });
    const replayTab = page.getByRole('tab', { name: 'Backtest' });
    await replayTab.click();
    await expect(page.getByRole('tab', { name: 'Backtest', selected: true })).toBeVisible({ timeout: 4000 });
    // The Backtest explainer names the non-live historical source.
    // ...behind the InfoHint next to the page title.
    await page.locator('.algo-title-group .info-btn').click();
    await expect(page.locator('.info-popout')).toContainText('historical data', { timeout: 4000 });
  });

  // 5. SimulatorPanel renders: Inputs MultiSelect, Accounts MultiSelect, correlation chip.
  test('5: Simulator form has Inputs · Accounts · correlation chip', async ({ page }) => {
    await setupSim(page);
    await gotoSimWorkspace(page);

    // The run form sits inside the collapsed "Run" card — open it first.
    const runCard = page.locator('details', { has: page.locator('#iter-inputs') });
    await runCard.locator('summary').first().click();
    await expect(runCard).toHaveJSProperty('open', true);

    const inputsSelect = page.locator('#iter-inputs');
    await expect(inputsSelect).toBeVisible({ timeout: 8000 });
    await expect(inputsSelect).toContainText(/positions/i);

    const accountsSelect = page.locator('#iter-accounts');
    await expect(accountsSelect).toBeVisible({ timeout: 4000 });

    const corrChip = page.locator('.iter-corr-chip').first();
    await expect(corrChip).toBeVisible();
    await expect(corrChip).toContainText(/correlation/i);
    await expect(corrChip).toContainText(/β\s*=\s*\d/);
  });

  // 6. iv-crush regime appears in /defaults.
  test('6: iv-crush regime is selectable', async ({ page }) => {
    await setupSim(page);
    await page.goto('/pulse', { waitUntil: 'domcontentloaded' });
    const dR = await simApi(page, 'GET', '/api/simulator/defaults');
    expect(dR.ok).toBeTruthy();
    const slugs = (dR.json.available_regimes || []).map((r) => r.slug);
    expect(slugs, 'iv-crush regime missing from /defaults').toContain('iv-crush');
  });

  // 7. Section structure always renders.
  test('7: Sim panel section headers always visible (or with empty placeholders)', async ({ page }) => {
    await setupSim(page);
    await gotoSimWorkspace(page);
    for (const label of ['Indices', 'Live activity', 'Positions summary', 'Past simulations']) {
      await expect(page.getByText(label, { exact: true }).first(), `section "${label}" not visible`).toBeAttached();
    }
    // The underlyings area has no header; it always shows either its charts or its empty placeholder.
    await expect(page.locator('.sim-charts, .sim-empty').first()).toBeAttached();
  });

  // 8. Iteration run end-to-end: start-run → status cycles → iteration row lands.
  test('8: iteration run completes with finite fees', async ({ page }) => {
    await setupSim(page);
    await page.goto('/admin/execution?tab=sim', { waitUntil: 'domcontentloaded' });

    await simApi(page, 'POST', '/api/simulator/stop');
    await simApi(page, 'POST', '/api/simulator/clear');

    const dR = await simApi(page, 'GET', '/api/simulator/defaults');
    expect(dR.ok).toBeTruthy();
    const regimes = dR.json.available_regimes || [];
    expect(regimes.length).toBeGreaterThan(0);
    const firstSlug = regimes[0].slug ?? regimes[0];

    const startR = await simApi(page, 'POST', '/api/simulator/start-run', {
      iterations: 1, max_minutes: 2, regimes: [firstSlug],
      agent_ids: null, seed: 42, force_close_on_timeout: true,
      seed_mode: 'live', rate_ms: 2000, spread_pct: 0.10,
    });
    expect(startR.ok, `start-run returned ${startR.status}`).toBe(true);
    expect(startR.json.positions_count).toBeGreaterThan(0);

    await waitForStatus(page, (s) => !s.active && !s.run_active);

    const itR = await simApi(page, 'GET', '/api/simulator/iterations?limit=5');
    const its = itR.json;
    const latest = (Array.isArray(its) ? its : its.iterations || [])[0];
    expect(latest, 'no iteration row after run').toBeTruthy();
    expect(latest.end_reason, 'end_reason should be set').toBeTruthy();
    expect(Number.isFinite(Number(latest.summary.total_fees)), 'fees must be finite').toBe(true);
  });

  // 9. Past simulations table + inline Re-run button after a run.
  test('9: Past simulations table renders with Re-run button', async ({ page }) => {
    await setupSim(page);
    await gotoSimWorkspace(page);
    // The iteration fixture is always present (mockSimApi), so the grid renders.
    const grid = page.locator('.sim-past-grid');
    await expect(grid).toBeVisible({ timeout: 8000 });
    await expect(grid.locator('.sim-past-rerun').first()).toBeVisible();
  });

  // 10. Iteration detail page has "Re-run iteration" button (not "Replay this").
  test('10: iteration detail button reads "Re-run iteration"', async ({ page }) => {
    await setupSim(page);
    await page.goto('/pulse', { waitUntil: 'domcontentloaded' });
    const itR = await simApi(page, 'GET', '/api/simulator/iterations?limit=1');
    expect(itR.ok).toBe(true);
    const row = (Array.isArray(itR.json) ? itR.json : itR.json.iterations || [])[0];
    expect(row, 'iterations fixture must provide one row').toBeTruthy();

    await page.goto(`/admin/simulator/iterations/${row.slug}`, { waitUntil: 'domcontentloaded' });
    const rerunBtn = page.locator('button:has-text("Re-run iteration")').first();
    await expect(rerunBtn).toBeVisible({ timeout: 8000 });
    await expect(page.locator('button:has-text("Replay this iteration")')).toHaveCount(0);
  });
});
