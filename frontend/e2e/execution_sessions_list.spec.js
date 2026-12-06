/**
 * execution_sessions_list.spec.js
 *
 * Sprint 22a (frontend half) — SessionsList.svelte, the new "Sessions"
 * tab on /admin/execution. History of every past AND current
 * paper/shadow/sim/replay session, generalizing RecordingsPanel.svelte's
 * sim-only "Replays" convention to every non-live execution mode.
 *
 * Mocks GET /api/admin/execution/sessions (the backend half's new
 * endpoint, built in parallel) so this spec is self-contained. If the
 * real backend lands at a different final path, only `api.js`'s
 * `fetchModeSessions()` needs a one-line fix — this spec's own route
 * glob targets `**\/api\/admin\/execution\/sessions*` to match it.
 *
 * Five quality dimensions:
 *  SSOT   — one mocked /sessions response drives every rendered row;
 *           mode pill classes reuse the app.css `.mode-pill-*` SSOT
 *           (same tokens SessionOwnershipBanner/LogPanel/ChaseCard use),
 *           not a bespoke color mapping.
 *  Perf   — route mock only; no real sim/replay driver spun up.
 *  Stale  — n/a (new surface, no superseded code path).
 *  Reuse  — same loginAsAdmin + page.route mock convention as
 *           execution_session_ownership_banner.spec.js.
 *  UX     — asserts mode pill text/class per row, an active (ended_at
 *           null) row is visually distinguished (RUNNING indicator) from
 *           an ended row, duration/timestamps render non-blank, the
 *           empty state shows for `{ sessions: [] }`, and a failed fetch
 *           (404) shows the error banner — NEVER the empty-state copy,
 *           since "fetch failed" and "fetch succeeded with nothing" must
 *           never be conflated (see CLAUDE.md's templates.js precedent).
 *
 * Sprint 22b appends the "Replay this session" action's own Playwright
 * coverage below the Sprint 22a suite: the button is enabled only for
 * an ended sim/replay row with `has_start_params: true`, disabled (with
 * a reason tooltip) for every other shape, a click POSTs the right
 * body to the new `/sessions/{id}/replay` endpoint, and a 409 response
 * surfaces the same `_modeConflict` banner + force-retry convention
 * `SimulatorPanel.svelte`'s own Start button already established.
 */

import { test, expect } from '@playwright/test';
import { loginAsAdmin } from './fixtures/auth.js';

/** @param {import('@playwright/test').Page} page */
async function openSessionsTab(page) {
  await page.goto('/admin/execution?tab=sessions', { waitUntil: 'domcontentloaded' });
}

function sessionsTable(page) {
  return page.locator('.sl-table').first();
}

const FIXTURE = {
  sessions: [
    {
      id: 104,
      mode: 'sim',
      owner: 'alice',
      started_at: '2026-12-05T09:30:00+05:30',
      ended_at: null,
      end_reason: null,
      order_count: 7,
      event_count: 142,
    },
    {
      id: 103,
      mode: 'replay',
      owner: 'bob',
      started_at: '2026-12-04T11:00:00+05:30',
      ended_at: '2026-12-04T11:45:00+05:30',
      end_reason: 'operator stop',
      order_count: 12,
      event_count: 310,
    },
    {
      id: 102,
      mode: 'paper',
      owner: 'carol',
      started_at: '2026-12-03T14:00:00+05:30',
      ended_at: '2026-12-03T16:00:00+05:30',
      end_reason: null,
      order_count: 3,
      event_count: 58,
    },
    {
      id: 101,
      mode: 'shadow',
      owner: null,
      started_at: '2026-12-02T08:05:00+05:30',
      ended_at: '2026-12-02T08:20:00+05:30',
      end_reason: 'mode switch to live',
      order_count: 0,
      event_count: 4,
    },
  ],
};

test.describe('Sessions list (admin/execution → Sessions tab)', () => {
  test.beforeEach(async ({ page }) => {
    await loginAsAdmin(page);
  });

  test('renders one row per session with the right mode pill, owner, duration', async ({ page }) => {
    await page.route('**/api/admin/execution/sessions*', (route) =>
      route.fulfill({
        status: 200,
        contentType: 'application/json',
        body: JSON.stringify(FIXTURE),
      })
    );

    await openSessionsTab(page);

    const table = sessionsTable(page);
    await table.waitFor({ state: 'visible', timeout: 15_000 });

    // One data row per fixture session (+1 header row, excluded by
    // .sl-row-head not matching .sl-row:not(.sl-row-head)).
    const rows = page.locator('.sl-row:not(.sl-row-head)');
    await expect(rows).toHaveCount(4);

    // Mode pills — class + text content per row, matching the app.css
    // `.mode-pill-*` SSOT exactly (sim/replay both resolve to the green
    // pill; paper -> sky; shadow -> orange).
    await expect(page.locator('.mode-pill-sim')).toContainText('SIM');
    await expect(page.locator('.mode-pill-replay')).toContainText('REPLAY');
    await expect(page.locator('.mode-pill-paper')).toContainText('PAPER');
    await expect(page.locator('.mode-pill-shadow')).toContainText('SHADOW');

    // Owner text, including the null-owner fallback.
    await expect(table).toContainText('alice');
    await expect(table).toContainText('bob');
    await expect(table).toContainText('carol');
    await expect(table).toContainText('—'); // null owner row

    // Event/order counts actually rendered.
    await expect(table).toContainText('142');
    await expect(table).toContainText('310');

    // end_reason shown as a secondary line for ended sessions.
    await expect(table).toContainText('operator stop');
    await expect(table).toContainText('mode switch to live');
  });

  test('a currently-active session (ended_at null) is visually distinguished with a RUNNING indicator', async ({ page }) => {
    await page.route('**/api/admin/execution/sessions*', (route) =>
      route.fulfill({
        status: 200,
        contentType: 'application/json',
        body: JSON.stringify(FIXTURE),
      })
    );

    await openSessionsTab(page);
    const table = sessionsTable(page);
    await table.waitFor({ state: 'visible', timeout: 15_000 });

    // Exactly one row (the sim session, ended_at: null) carries the
    // active-row class + RUNNING indicator; the three ended sessions do not.
    const activeRows = page.locator('.sl-row-active');
    await expect(activeRows).toHaveCount(1);
    await expect(activeRows.first()).toContainText('alice');
    await expect(activeRows.first().locator('.sl-live')).toContainText('RUNNING');

    // Duration for the active row renders a sensible non-blank string
    // (computed against "now", not a literal — just assert it's not
    // the "—" no-data fallback and not empty).
    const durationText = await activeRows.first().locator('.sl-col-duration').textContent();
    expect((durationText || '').trim()).not.toBe('');
    expect((durationText || '').trim()).not.toBe('—');

    // An ended row shows its real ended_at timestamp, not a RUNNING badge.
    const endedRow = rowForOwner(page, 'bob');
    await expect(endedRow.locator('.sl-live')).toHaveCount(0);
  });

  test('empty state renders when the backend returns zero sessions', async ({ page }) => {
    await page.route('**/api/admin/execution/sessions*', (route) =>
      route.fulfill({
        status: 200,
        contentType: 'application/json',
        body: JSON.stringify({ sessions: [] }),
      })
    );

    await openSessionsTab(page);

    await expect(page.locator('.es-title')).toHaveText('No sessions yet', { timeout: 15_000 });
    await expect(page.locator('.sl-table')).toHaveCount(0);
  });

  test('a failed first fetch shows the error banner, never the empty-state copy', async ({ page }) => {
    // Simulates the real-world case this spec is built to guard against:
    // the endpoint path is a guess reconciled after both sprint halves
    // land, so a 404 is the realistic first response if the guess is
    // off. A friendly "No sessions yet" here would silently hide that
    // path mismatch from the operator.
    await page.route('**/api/admin/execution/sessions*', (route) =>
      route.fulfill({
        status: 404,
        contentType: 'application/json',
        body: JSON.stringify({ detail: 'Not Found' }),
      })
    );

    await openSessionsTab(page);

    await expect(page.locator('.sl-err')).toBeVisible({ timeout: 15_000 });
    await expect(page.locator('.es-title')).toHaveCount(0);
    await expect(page.locator('.sl-table')).toHaveCount(0);
  });
});

/** Locate the data row whose owner column contains `owner`. */
function rowForOwner(page, owner) {
  return page.locator('.sl-row:not(.sl-row-head)', { hasText: owner });
}

// ---------------------------------------------------------------------------
// Sprint 22b — "Replay this session"
// ---------------------------------------------------------------------------

const REPLAY_FIXTURE = {
  sessions: [
    {
      id: 201,
      mode: 'sim',
      owner: 'alice',
      started_at: '2026-12-01T09:00:00+05:30',
      ended_at: '2026-12-01T09:30:00+05:30',
      end_reason: 'released',
      order_count: 2,
      event_count: 10,
      has_start_params: true,
    },
    {
      id: 202,
      mode: 'replay',
      owner: 'bob',
      started_at: '2026-12-02T09:00:00+05:30',
      ended_at: null, // still running
      end_reason: null,
      order_count: 0,
      event_count: 0,
      has_start_params: true,
    },
    {
      id: 203,
      mode: 'paper',
      owner: 'carol',
      started_at: '2026-12-03T09:00:00+05:30',
      ended_at: '2026-12-03T10:00:00+05:30',
      end_reason: null,
      order_count: 1,
      event_count: 3,
      has_start_params: false,
    },
    {
      id: 204,
      mode: 'sim',
      owner: 'dave',
      started_at: '2026-12-04T09:00:00+05:30',
      ended_at: '2026-12-04T09:10:00+05:30',
      end_reason: 'released',
      order_count: 0,
      event_count: 0,
      has_start_params: false, // predates replay-from-session
    },
  ],
};

test.describe('Replay this session (Sprint 22b)', () => {
  test.beforeEach(async ({ page }) => {
    await loginAsAdmin(page);
    await page.route('**/api/admin/execution/sessions*', (route) => {
      if (route.request().method() !== 'GET') return route.fallback();
      return route.fulfill({
        status: 200,
        contentType: 'application/json',
        body: JSON.stringify(REPLAY_FIXTURE),
      });
    });
  });

  test('enabled only for an ended sim/replay row with has_start_params; disabled otherwise', async ({ page }) => {
    await openSessionsTab(page);
    const table = sessionsTable(page);
    await table.waitFor({ state: 'visible', timeout: 15_000 });

    // id 201 — sim, ended, has_start_params:true → enabled.
    await expect(rowForOwner(page, 'alice').locator('.sl-replay-btn')).toBeEnabled();
    // id 202 — replay, STILL RUNNING, has_start_params:true → disabled.
    await expect(rowForOwner(page, 'bob').locator('.sl-replay-btn')).toBeDisabled();
    // id 203 — paper, has_start_params:false → disabled (mode alone rules it out).
    await expect(rowForOwner(page, 'carol').locator('.sl-replay-btn')).toBeDisabled();
    // id 204 — sim, ended, but has_start_params:false → disabled.
    await expect(rowForOwner(page, 'dave').locator('.sl-replay-btn')).toBeDisabled();

    // Each disabled row carries a reason in its tooltip, not a bare
    // "coming later" placeholder (that copy is Sprint 22a's own, now
    // superseded).
    await expect(rowForOwner(page, 'bob').locator('.sl-replay-btn'))
      .toHaveAttribute('title', /still running/i);
    await expect(rowForOwner(page, 'carol').locator('.sl-replay-btn'))
      .toHaveAttribute('title', /no stored scenario or date range/i);
    await expect(rowForOwner(page, 'dave').locator('.sl-replay-btn'))
      .toHaveAttribute('title', /no stored start params/i);
  });

  test('clicking Replay POSTs { force: false } to /sessions/{id}/replay and toasts on success', async ({ page }) => {
    const posts = [];
    await page.route('**/api/admin/execution/sessions/201/replay', (route) => {
      posts.push(route.request());
      return route.fulfill({
        status: 200, contentType: 'application/json',
        body: JSON.stringify({ active: true, scenario_slug: 'demo' }),
      });
    });

    await openSessionsTab(page);
    const table = sessionsTable(page);
    await table.waitFor({ state: 'visible', timeout: 15_000 });

    await rowForOwner(page, 'alice').locator('.sl-replay-btn').click();

    await expect.poll(() => posts.length, { timeout: 5_000 }).toBeGreaterThan(0);
    expect(posts[0].method()).toBe('POST');
    expect(posts[0].postDataJSON()).toEqual({ force: false });

    await expect(page.locator('.rbq-toast-msg', { hasText: /Replaying session #201/i }))
      .toBeVisible({ timeout: 5_000 });
  });

  test('a 409 conflict shows the per-row banner; Force takeover & retry resends with force:true', async ({ page }) => {
    const posts = [];
    await page.route('**/api/admin/execution/sessions/201/replay', (route) => {
      const body = route.request().postDataJSON();
      posts.push(body);
      if (body?.force) {
        return route.fulfill({
          status: 200, contentType: 'application/json',
          body: JSON.stringify({ active: true }),
        });
      }
      return route.fulfill({
        status: 409, contentType: 'application/json',
        body: JSON.stringify({
          detail: 'sim session owned by zoe since 2026-12-01T09:00:00+05:30; '
            + 'stop it or pass force=true (admin/designated)',
        }),
      });
    });

    await openSessionsTab(page);
    const table = sessionsTable(page);
    await table.waitFor({ state: 'visible', timeout: 15_000 });

    await rowForOwner(page, 'alice').locator('.sl-replay-btn').click();

    const banner = page.locator('.sl-conflict');
    await expect(banner).toBeVisible({ timeout: 5_000 });
    await expect(banner).toContainText('zoe');

    await banner.locator('.sl-conflict-retry').click();

    await expect.poll(() => posts.length, { timeout: 5_000 }).toBeGreaterThanOrEqual(2);
    expect(posts[1]).toEqual({ force: true });
    await expect(banner).toHaveCount(0, { timeout: 5_000 });
  });
});
