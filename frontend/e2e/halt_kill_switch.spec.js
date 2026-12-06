/**
 * halt_kill_switch.spec.js — Sprint 4 (D1) HALT kill switch.
 *
 * Confirms, on a MOCKED prod branch (never real prod, never a real
 * backend setting mutation — same convention `cancel_all_orders_cli.spec.js`
 * and `console_relocation_cli_scope.spec.js` already established for
 * `/api/admin/execution/mode`):
 *   1. The standalone HALT toggle button is visible beside the mode chip
 *      on prod — never buried inside the mode dropdown.
 *   2. Clicking it opens the danger ConfirmModal with the expected
 *      title/message, BEFORE any POST reaches the backend.
 *   3. Confirming posts `{ mode: 'halt' }` to
 *      `/api/admin/execution/mode` and the navbar chip updates to HALT.
 *   4. Cancelling the dialog never posts anything and the chip stays
 *      unchanged.
 *
 * `GET`/`POST /api/admin/execution/mode` are mocked at the network
 * boundary via a small stateful handler — never a real backend flag
 * flip, and never real prod (`page.route` intercepts regardless of
 * which backend branch Playwright's configured base URL actually
 * points at).
 */

import { test, expect } from '@playwright/test';
import { loginAsAdmin } from './fixtures/auth.js';

test.use({ projects: ['chromium-desktop'] });

const TIMEOUT = 20_000;

/** Mocks GET/POST /api/admin/execution/mode with a small in-memory
 *  state machine so the chip reflects whatever the last POST set,
 *  exactly like the real backend would. */
function mockExecutionMode(/** @type {import('@playwright/test').Page} */ page) {
  const state = { mode: 'live', halt_live_trading: false };
  /** @type {{ mode: string } | null} */
  const posted = { body: null };

  // Real prod shape — `execution.py` `_PROD_MODES = ["live", "halt"]`.
  // Prod is live-only: paper/shadow/sim/replay are dev-only and must never
  // appear in a branch:'main' response, or this spec would not exercise the
  // real prod dropdown it is testing HALT against.
  const allowed_modes = ['live', 'halt'];

  page.route('**/api/admin/execution/mode', async (route) => {
    const req = route.request();
    if (req.method() === 'GET') {
      await route.fulfill({
        status: 200, contentType: 'application/json',
        body: JSON.stringify({
          mode: state.mode, branch: 'main', allowed_modes,
          halt_live_trading: state.halt_live_trading,
        }),
      });
      return;
    }
    // POST
    const body = req.postDataJSON();
    posted.body = body;
    if (body?.mode === 'halt') {
      state.mode = 'halt';
      state.halt_live_trading = true;
    } else if (body?.mode === 'live') {
      state.mode = 'live';
      state.halt_live_trading = false;
    } else {
      state.mode = body?.mode ?? state.mode;
    }
    await route.fulfill({
      status: 200, contentType: 'application/json',
      body: JSON.stringify({
        mode: state.mode, branch: 'main', allowed_modes,
        halt_live_trading: state.halt_live_trading,
      }),
    });
  });

  return posted;
}

async function waitForModeBadge(/** @type {import('@playwright/test').Page} */ page, /** @type {string} */ mode) {
  await expect(page.locator(`button.mode-trigger[data-mode="${mode}"]`).first())
    .toBeVisible({ timeout: TIMEOUT });
}

test.describe('HALT kill switch (Sprint 4, D1) — mocked prod branch', () => {
  test.beforeEach(async ({ page }) => {
    await loginAsAdmin(page);
  });

  test('HALT toggle is visible beside the mode chip on prod, never inside the dropdown', async ({ page }) => {
    mockExecutionMode(page);
    await page.goto('/dashboard');
    await waitForModeBadge(page, 'live');

    const haltBtn = page.locator('button.algo-halt-toggle').first();
    await expect(haltBtn).toBeVisible({ timeout: TIMEOUT });
    await expect(haltBtn).toHaveText(/HALT/);
    await expect(haltBtn).toBeEnabled();

    // Open the mode dropdown and confirm it has no second HALT entry.
    await page.locator('button.mode-trigger').first().click();
    const dropdown = page.locator('ul.mode-combo-dropdown');
    await expect(dropdown).toBeVisible({ timeout: TIMEOUT });
    await expect(dropdown.locator('button:has-text("HALT")')).toHaveCount(0);
  });

  test('clicking HALT opens the danger confirm dialog before any POST fires', async ({ page }) => {
    const posted = mockExecutionMode(page);
    await page.goto('/dashboard');
    await waitForModeBadge(page, 'live');

    await page.locator('button.algo-halt-toggle').first().click();

    // `[role="dialog"]` alone also matches the (hidden) chase-drawer
    // overlay elsewhere on the page — ConfirmModal's own ModalShell
    // instance is distinguished by its aria-label.
    const modal = page.locator('[role="dialog"][aria-label="Confirm action"]').first();
    await expect(modal).toBeVisible({ timeout: TIMEOUT });
    await expect(modal).toContainText('Halt all live agent actions?');

    // No POST has fired yet — only the confirm click below should send one.
    expect(posted.body).toBeNull();

    // Cancel — dialog closes, chip stays LIVE, still no POST.
    await modal.locator('.cm-cancel, button:has-text("Cancel")').first().click();
    await expect(modal).not.toBeVisible({ timeout: TIMEOUT });
    expect(posted.body).toBeNull();
    await waitForModeBadge(page, 'live');
  });

  test('confirming HALT posts {mode: "halt"} and the chip updates to HALT', async ({ page }) => {
    const posted = mockExecutionMode(page);
    await page.goto('/dashboard');
    await waitForModeBadge(page, 'live');

    await page.locator('button.algo-halt-toggle').first().click();
    const modal = page.locator('[role="dialog"][aria-label="Confirm action"]').first();
    await expect(modal).toBeVisible({ timeout: TIMEOUT });

    await modal.locator('.cm-confirm, button:has-text("Halt")').last().click();
    await expect(modal).not.toBeVisible({ timeout: TIMEOUT });

    await waitForModeBadge(page, 'halt');
    // api.js always sends a `force` field (S15, owned sessions) — match on
    // the fields this test actually cares about, not the full body shape.
    expect(posted.body).toMatchObject({ mode: 'halt' });

    // The toggle disables once already halted — the only way out is LIVE.
    const haltBtn = page.locator('button.algo-halt-toggle').first();
    await expect(haltBtn).toBeDisabled();
  });
});
