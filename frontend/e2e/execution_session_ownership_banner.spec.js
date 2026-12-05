/**
 * execution_session_ownership_banner.spec.js
 *
 * Sprint 15 (frontend half) — the site-wide SessionOwnershipBanner
 * rendered near the navbar (ImpersonationBanner sibling), surfacing
 * whenever ANY operator holds the system-wide non-live execution
 * session (sim/replay/paper/shadow) — visible from every page, not
 * only /admin/execution.
 *
 * Mocks GET /api/admin/execution/mode's new `session` field (the
 * parallel backend half, not yet merged at spec-authoring time) so
 * this spec is self-contained and doesn't depend on a real third-party
 * session existing on dev.
 *
 * Five quality dimensions:
 *  SSOT   — one mocked /mode response drives both the mode chip AND
 *           the banner (same shape the real backend/api/routes/
 *           execution.py SessionInfo struct returns).
 *  Perf   — route mocks only; no real sim/replay driver spun up.
 *  Stale  — n/a (new surface).
 *  Reuse  — same loginAsAdmin + page.route mock convention as
 *           dhan_stale_persist.spec.js / draft_positions_pulse.spec.js.
 *  UX     — asserts the actual rendered text ("PAPER running — started
 *           by alice") and that both buttons are visible + clickable,
 *           plus the core Restart correctness proof: the /start request
 *           body matches the /status snapshot's own parameters
 *           (with the documented spread_pct percent<->fraction fix).
 */

import { test, expect } from '@playwright/test';
import { loginAsAdmin } from './fixtures/auth.js';

// Route-mocked spec — meant to run against the LOCAL dev server (the
// default `baseURL` in playwright.config.js) so it exercises these
// uncommitted frontend changes directly, same convention as
// dhan_stale_persist.spec.js. Deliberately does NOT hardcode a
// dev.ramboq.com fallback (that pattern is for specs asserting against
// the REAL currently-deployed build, not this one).

/** @param {import('@playwright/test').Page} page */
async function openAlgoPage(page) {
  await page.goto('/pulse', { waitUntil: 'domcontentloaded' });
}

/** Locator for the banner's root element. */
function banner(page) {
  return page.locator('.sob-banner').first();
}

test.describe('Session ownership banner (navbar)', () => {
  test.beforeEach(async ({ page }) => {
    await loginAsAdmin(page);
  });

  test('renders with real owner text and both Close/Restart buttons', async ({ page }) => {
    await page.route('**/api/admin/execution/mode*', (route) => {
      if (route.request().method() !== 'GET') return route.continue();
      return route.fulfill({
        status: 200,
        contentType: 'application/json',
        body: JSON.stringify({
          mode: 'paper',
          branch: 'dev',
          allowed_modes: ['idle', 'paper', 'sim', 'shadow', 'replay'],
          halt_live_trading: false,
          session: { mode: 'paper', owner: 'alice', started_at: '2026-12-05T09:02:00+05:30' },
        }),
      });
    });

    await openAlgoPage(page);

    const b = banner(page);
    await b.waitFor({ state: 'visible', timeout: 15_000 });
    await expect(b).toContainText('PAPER');
    await expect(b).toContainText('started by');
    await expect(b).toContainText('alice');

    await expect(b.locator('button', { hasText: 'Close' })).toBeVisible();
    await expect(b.locator('button', { hasText: 'Restart' })).toBeVisible();
  });

  test('Close (paper session) posts idle and the banner disappears after refresh', async ({ page }) => {
    let closed = false;
    /** @type {any[]} */
    const postBodies = [];

    await page.route('**/api/admin/execution/mode*', (route) => {
      const method = route.request().method();
      if (method === 'POST') {
        postBodies.push(route.request().postDataJSON());
        closed = true;
        return route.fulfill({
          status: 200,
          contentType: 'application/json',
          body: JSON.stringify({
            mode: 'idle', branch: 'dev',
            allowed_modes: ['idle', 'paper', 'sim', 'shadow', 'replay'],
            halt_live_trading: false,
          }),
        });
      }
      // GET — stateful: active session until Close succeeds, then null.
      return route.fulfill({
        status: 200,
        contentType: 'application/json',
        body: JSON.stringify({
          mode: closed ? 'idle' : 'paper',
          branch: 'dev',
          allowed_modes: ['idle', 'paper', 'sim', 'shadow', 'replay'],
          halt_live_trading: false,
          session: closed
            ? null
            : { mode: 'paper', owner: 'bob', started_at: '2026-12-05T09:02:00+05:30' },
        }),
      });
    });

    await openAlgoPage(page);
    const b = banner(page);
    await b.waitFor({ state: 'visible', timeout: 15_000 });

    await b.locator('button', { hasText: 'Close' }).click();

    // The POST that actually closed it must target `idle`, never a
    // second guess at the owner's mode.
    await expect.poll(() => postBodies.length).toBeGreaterThan(0);
    expect(postBodies[0]).toMatchObject({ mode: 'idle' });

    // Banner must disappear once the follow-up GET /mode confirms the
    // session is gone — proves Close re-polls rather than just trusting
    // its own optimistic guess.
    await expect(banner(page)).toHaveCount(0, { timeout: 10_000 });
  });

  test('Restart (sim session) reads /status, stops, then starts with the SAME parameters', async ({ page }) => {
    /** @type {any[]} */
    const startBodies = [];
    let stopped = false;

    await page.route('**/api/admin/execution/mode*', (route) => {
      if (route.request().method() !== 'GET') return route.continue();
      return route.fulfill({
        status: 200,
        contentType: 'application/json',
        body: JSON.stringify({
          mode: 'sim', branch: 'dev',
          allowed_modes: ['idle', 'paper', 'sim', 'shadow', 'replay'],
          halt_live_trading: false,
          session: { mode: 'sim', owner: 'carol', started_at: '2026-12-05T10:00:00+05:30' },
        }),
      });
    });

    // The original run's real snapshot — the source of truth Restart
    // must reproduce exactly (with the known spread_pct fraction->percent
    // conversion; see sessionRestart.js).
    await page.route('**/api/simulator/status*', (route) =>
      route.fulfill({
        status: 200,
        contentType: 'application/json',
        body: JSON.stringify({
          active: true,
          scenario: 'rally',
          rate_ms: 1500,
          seed_mode: 'live',
          only_agent_ids: [],
          positions_every_n_ticks: 4,
          market_state_preset: 'mid_session',
          spread_pct: 0.002,   // internal fraction -> 0.20 percent on restart
          run_active: false,
        }),
      })
    );

    await page.route('**/api/simulator/stop', (route) => {
      stopped = true;
      return route.fulfill({
        status: 200, contentType: 'application/json',
        body: JSON.stringify({ active: false }),
      });
    });

    await page.route('**/api/simulator/start', (route) => {
      startBodies.push(route.request().postDataJSON());
      return route.fulfill({
        status: 200, contentType: 'application/json',
        body: JSON.stringify({ active: true, scenario: 'rally' }),
      });
    });

    await openAlgoPage(page);
    const b = banner(page);
    await b.waitFor({ state: 'visible', timeout: 15_000 });

    await b.locator('button', { hasText: 'Restart' }).click();

    await expect.poll(() => startBodies.length).toBeGreaterThan(0);
    expect(stopped).toBe(true);

    const body = startBodies[0];
    expect(body.scenario).toBe('rally');
    expect(body.rate_ms).toBe(1500);
    expect(body.seed_mode).toBe('live');
    expect(body.positions_every_n_ticks).toBe(4);
    expect(body.market_state_preset).toBe('mid_session');
    // Core correctness proof: 0.002 (fraction, from /status) -> 0.20
    // (percent, the /start wire shape) — NOT 0.002 verbatim.
    expect(body.spread_pct).toBeCloseTo(0.20, 6);
  });
});
