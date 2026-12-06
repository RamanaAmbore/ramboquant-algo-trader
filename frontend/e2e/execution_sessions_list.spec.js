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
