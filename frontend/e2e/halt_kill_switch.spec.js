/**
 * halt_kill_switch.spec.js — Sprint 4 (D1) HALT kill switch, pill-merge edition.
 *
 * The LIVE badge and the LOCK/HALT kill switch are ONE element now: the
 * `.mode-trigger` pill in `frontend/src/routes/(algo)/+layout.svelte`.
 * On prod a designated operator (`can_toggle_live_lock: true`) gets
 * `data-pill-action="toggle"` and a click direct-toggles LIVE<->HALT via
 * the confirm-dialog-gated `pickMode()`. There is no standalone
 * `.algo-halt-toggle` button any more.
 *
 * Confirms, on a MOCKED prod branch (never real prod, never a real backend
 * setting mutation):
 *   1. The merged pill is the only LOCK/LIVE control; no `.algo-halt-toggle`.
 *   2. Clicking the pill in LIVE opens the danger confirm BEFORE any POST.
 *   3. Confirming posts `{mode:'halt'}`; the pill flips to data-mode="halt"
 *      and reads "LOCK".
 *   4. From LOCK, clicking the pill opens the LIVE confirm; confirming posts
 *      `{mode:'live'}` and the pill flips back.
 *   5. Cancel on either direction never posts and leaves the mode unchanged.
 *
 * `GET`/`POST /api/admin/execution/mode` are mocked with a small stateful
 * handler, so the pill reflects whatever the last POST set.
 */

import { test, expect } from '@playwright/test';
import { loginAsAdmin } from './fixtures/auth.js';

test.use({ projects: ['chromium-desktop'] });

const TIMEOUT = 20_000;

/** Mocks GET/POST /api/admin/execution/mode with a stateful handler.
 *  Returns `posted.body` = last POST body (null until one is sent). */
function mockExecutionMode(/** @type {import('@playwright/test').Page} */ page) {
  const state = { mode: 'live', halt_live_trading: false };
  /** @type {{ body: any }} */
  const posted = { body: null };

  // Real prod shape — `_PROD_MODES = ["live", "halt"]`.
  const allowed_modes = ['live', 'halt'];

  page.route('**/api/admin/execution/mode', async (route) => {
    const req = route.request();
    if (req.method() === 'GET') {
      await route.fulfill({
        status: 200, contentType: 'application/json',
        body: JSON.stringify({
          mode: state.mode, branch: 'main', allowed_modes,
          halt_live_trading: state.halt_live_trading,
          can_toggle_live_lock: true,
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
    }
    await route.fulfill({
      status: 200, contentType: 'application/json',
      body: JSON.stringify({
        mode: state.mode, branch: 'main', allowed_modes,
        halt_live_trading: state.halt_live_trading,
        can_toggle_live_lock: true,
      }),
    });
  });

  return posted;
}

/** The visible merged pill for a given mode (desktop or mobile instance). */
function pill(/** @type {import('@playwright/test').Page} */ page, /** @type {string} */ mode) {
  return page.locator(`button.mode-trigger[data-mode="${mode}"]:visible`).first();
}

async function waitForPill(/** @type {import('@playwright/test').Page} */ page, /** @type {string} */ mode) {
  await expect(pill(page, mode)).toBeVisible({ timeout: TIMEOUT });
}

function confirmDialog(/** @type {import('@playwright/test').Page} */ page) {
  // `[role="dialog"]` alone also matches the hidden chase-drawer overlay;
  // ConfirmModal's own ModalShell is distinguished by its aria-label.
  return page.locator('[role="dialog"][aria-label="Confirm action"]').first();
}

test.describe('HALT kill switch (Sprint 4, D1) — merged pill, mocked prod branch', () => {
  test.beforeEach(async ({ page }) => {
    await loginAsAdmin(page);
  });

  test('the LIVE pill is the kill switch: direct-toggle action, no standalone LOCK button, no caret', async ({ page }) => {
    mockExecutionMode(page);
    await page.goto('/dashboard');
    await waitForPill(page, 'live');

    const p = pill(page, 'live');
    await expect(p).toHaveAttribute('data-pill-action', 'toggle');
    await expect(p.locator('.mode-trigger-caret')).toHaveCount(0);
    await expect(p).toBeEnabled();
    // The old standalone kill-switch button is gone from the DOM.
    await expect(page.locator('button.algo-halt-toggle')).toHaveCount(0);

    // Clicking a direct-toggle pill must NOT open the mode dropdown.
    await p.click();
    await expect(confirmDialog(page)).toBeVisible({ timeout: TIMEOUT });
    await expect(page.locator('ul.mode-combo-dropdown')).toHaveCount(0);
    // Dismiss so later tests start clean.
    await confirmDialog(page).locator('.cm-cancel, button:has-text("Cancel")').first().click();
  });

  test('clicking the LIVE pill opens the danger confirm before any POST fires; cancel leaves LIVE unchanged', async ({ page }) => {
    const posted = mockExecutionMode(page);
    await page.goto('/dashboard');
    await waitForPill(page, 'live');

    await pill(page, 'live').click();
    const modal = confirmDialog(page);
    await expect(modal).toBeVisible({ timeout: TIMEOUT });
    await expect(modal).toContainText('Halt all live agent actions?');

    // No POST has fired yet — only the confirm click may send one.
    expect(posted.body).toBeNull();

    await modal.locator('.cm-cancel, button:has-text("Cancel")').first().click();
    await expect(modal).not.toBeVisible({ timeout: TIMEOUT });
    expect(posted.body).toBeNull();
    await waitForPill(page, 'live');
  });

  test('confirming HALT posts {mode:"halt"} and the pill flips to LOCK; cancel on the reverse confirm posts nothing', async ({ page }) => {
    const posted = mockExecutionMode(page);
    await page.goto('/dashboard');
    await waitForPill(page, 'live');

    // LIVE -> LOCK
    await pill(page, 'live').click();
    const modal = confirmDialog(page);
    await expect(modal).toBeVisible({ timeout: TIMEOUT });
    await modal.locator('button:has-text("Halt")').last().click();
    await expect(modal).not.toBeVisible({ timeout: TIMEOUT });

    await waitForPill(page, 'halt');
    // api.js always sends a `force` field (S15) — match only the mode.
    expect(posted.body).toMatchObject({ mode: 'halt' });

    // Display-only rename: reads LOCK, never HALT; data-mode stays 'halt'.
    const haltPill = pill(page, 'halt');
    await expect(haltPill).toHaveText(/LOCK/);
    await expect(haltPill).not.toHaveText(/HALT/);
    await expect(haltPill).toHaveAttribute('data-pill-action', 'toggle');
    await expect(page.locator('button.algo-halt-toggle')).toHaveCount(0);

    // LOCK -> LIVE: opens the LIVE confirm, cancel posts nothing new.
    await haltPill.click();
    const liveModal = confirmDialog(page);
    await expect(liveModal).toBeVisible({ timeout: TIMEOUT });
    await expect(liveModal).toContainText('Switch to LIVE mode?');
    expect(posted.body).toMatchObject({ mode: 'halt' });
    await liveModal.locator('.cm-cancel, button:has-text("Cancel")').first().click();
    await expect(liveModal).not.toBeVisible({ timeout: TIMEOUT });
    expect(posted.body).toMatchObject({ mode: 'halt' });
    await waitForPill(page, 'halt');
  });

  test('confirming LIVE from LOCK posts {mode:"live"} and the pill flips back to LIVE', async ({ page }) => {
    const posted = mockExecutionMode(page);
    await page.goto('/dashboard');
    await waitForPill(page, 'live');

    // Engage LOCK first.
    await pill(page, 'live').click();
    await confirmDialog(page).locator('button:has-text("Halt")').last().click();
    await waitForPill(page, 'halt');

    // Release back to LIVE.
    await pill(page, 'halt').click();
    const modal = confirmDialog(page);
    await expect(modal).toBeVisible({ timeout: TIMEOUT });
    expect(posted.body).toMatchObject({ mode: 'halt' });
    await modal.locator('button:has-text("Switch to LIVE")').last().click();
    await expect(modal).not.toBeVisible({ timeout: TIMEOUT });

    await waitForPill(page, 'live');
    expect(posted.body).toMatchObject({ mode: 'live' });
  });
});
