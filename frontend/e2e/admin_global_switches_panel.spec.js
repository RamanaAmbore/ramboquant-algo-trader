// Admin Settings page: Global Switches panel (PATCH /api/admin/global-switches).
// paper_trading_mode is a real risk switch (prod-wide, every account) — gets
// an explicit danger-styled warning + ConfirmModal gate. default_agent_trade_mode
// is a softer per-create default, saved directly via Select.
//
// 2026-10: previously-unexposed GlobalSwitchesResponse fields got their
// first UI here — expiry_close_hold_enabled / template_exit_hold_enabled
// (review-hold booleans, danger-confirm-gated on the OFF/"auto" direction,
// same treatment as paper_trading_mode). Source-level guards read the real
// page source + api.js wrapper; the live-browser block drives the actual
// DOM.
//
// 2026-11 (Track 3, T3.4, Bracket/Template/GTT removal): the
// template_exit_hold_enabled toggle was removed from this page — the
// backend's HoldCategory.TEMPLATE_EXIT category no longer exists, so
// nothing checks the flag server-side anymore (see order_hold_gate.py's
// own comment on TEMPLATE_EXIT_RELEASED_KEY). The backend route/schema
// field itself is untouched (backend out of scope for this frontend-only
// sub-sprint). expiry_close_hold_enabled is a DIFFERENT, still-live toggle
// (HoldCategory.EXPIRY_CLOSE) and is unaffected.
//
// 2026-11-24 (audit finding #17): expiry_close_lead_minutes_mcx/nfo (the
// numeric lead-time inputs) were removed entirely — their one backend
// reader, order_hold_gate.py:cutoff_for()/before_cutoff(), had zero live
// callers and was removed in the same commit. Both the panel's handlers
// and the tests that covered them are gone.

import { test, expect } from '@playwright/test';
import { readFileSync } from 'fs';
import { loginAsAdmin } from './fixtures/auth.js';

const pageSrc = readFileSync(
  new URL('../src/routes/(algo)/admin/settings/+page.svelte', import.meta.url).pathname, 'utf8'
);
const apiSrc = readFileSync(
  new URL('../src/lib/api.js', import.meta.url).pathname, 'utf8'
);

test.describe('admin/settings — Global Switches panel', () => {
  test('api.js exposes a PATCH wrapper following the existing _patch convention', () => {
    expect(apiSrc).toMatch(/export const updateGlobalSwitches = \(payload\) =>\s*\n\s*_patch\('\/admin\/global-switches', payload, \{ auth: true \}\);/);
  });

  test('api.js exposes the renderer-list GET for the automation builder', () => {
    expect(apiSrc).toMatch(/export const fetchAgentRenderers = \(\) => _get\('\/agents\/renderers', \{ auth: true \}\);/);
  });

  test('panel section exists, gated the same way as the rest of the settings page', () => {
    expect(pageSrc).toMatch(/<h3 class="section-heading">Global Switches<\/h3>/);
  });

  test('paper_trading_mode shows a dev-only kill-switch warning, not the stale prod-wide wording', () => {
    const section = pageSrc.slice(
      pageSrc.indexOf('Global Switches —'),
      pageSrc.indexOf('{#if execRows.length}')
    );
    expect(section).toMatch(/font-mono text-\[var\(--algo-sky\)\]">paper_trading_mode</);
    // Sprint 6 (D1/OD-4b) made this dev-only — prod refuses the PATCH
    // with 400 and has its own halt_live_trading switch on the navbar.
    // The old "Affects every account, prod-wide" wording is gone; it
    // would be actively wrong now (the flag has zero prod effect).
    expect(section).not.toMatch(/Affects every account, prod-wide — flips real-money execution\./);
    expect(section).toMatch(/Dev-wide kill switch for non-live modes/);
    expect(section).toMatch(/Dev-only — prod uses the HALT toggle in the navbar instead\./);
  });

  test('paper_trading_mode toggle is branch-gated via the algoStatus context, disabled on prod', () => {
    expect(pageSrc).toMatch(/const _algoStatus = getContext\('algoStatus'\);/);
    expect(pageSrc).toMatch(/const _isProdBranch = \$derived\(_algoStatus\?\.branch === 'main'\);/);
    const fn = pageSrc.slice(
      pageSrc.indexOf('async function toggleGlobalPaperMode()'),
      pageSrc.indexOf('async function toggleGlobalPaperMode()') + 200
    );
    // The handler itself refuses to act on prod (belt-and-braces — the
    // button is also `disabled` in the template below).
    expect(fn).toMatch(/if \(!globalSwitches \|\| _isProdBranch\) return;/);
    const section = pageSrc.slice(
      pageSrc.indexOf('Global Switches —'),
      pageSrc.indexOf('{#if execRows.length}')
    );
    expect(section).toMatch(/disabled=\{globalSwitches == null \|\| _isProdBranch\}/);
  });

  test('Global Switches panel uses design tokens, not off-palette literals', () => {
    const section = pageSrc.slice(
      pageSrc.indexOf('Global Switches —'),
      pageSrc.indexOf('{#if execRows.length}')
    );
    // No raw hex literal for the sky accent anywhere in this panel.
    expect(section).not.toMatch(/text-\[#7dd3fc\]/);
    // No Tailwind emerald/red utility classes — must route through the
    // --algo-green / --algo-red tokens like the rest of the page.
    expect(section).not.toMatch(/bg-emerald-500\/15 text-emerald-300/);
    expect(section).not.toMatch(/bg-red-500\/20 text-red-300/);
    // Status pills use the pre-mixed bg tokens (Tailwind opacity-suffix on
    // var() is unreliable — admin_tailwind_opacity_bug.spec.js P0 #3).
    expect(section).toMatch(/bg-\[var\(--algo-green-bg-mid\)\] text-\[var\(--algo-green\)\]/);
    expect(section).toMatch(/bg-\[var\(--algo-red-bg-strong\)\] text-\[var\(--algo-red\)\]/);
  });

  test('paper_trading_mode flip is gated behind ConfirmModal with danger:true', () => {
    expect(pageSrc).toMatch(/<ConfirmModal bind:this=\{_globalSwitchConfirmRef\} \/>/);
    const fn = pageSrc.slice(
      pageSrc.indexOf('async function toggleGlobalPaperMode()'),
      pageSrc.indexOf('async function toggleGlobalPaperMode()') + 900
    );
    expect(fn).toMatch(/_globalSwitchConfirmRef\?\.ask\(\{/);
    expect(fn).toMatch(/danger: true,/);
    expect(fn).toMatch(/await updateGlobalSwitches\(\{ paper_trading_mode: next \}\);/);
  });

  test('default_agent_trade_mode reads its current value from the canonical GET, writes via PATCH', () => {
    expect(pageSrc).toMatch(/value=\{globalSwitches\?\.default_agent_trade_mode \|\| 'paper'\}/);
    expect(pageSrc).toMatch(/await updateGlobalSwitches\(\{ default_agent_trade_mode: v \}\);/);
  });

  test('globalSwitches state is sourced from the real GET /admin/global-switches, not inferred', () => {
    expect(apiSrc).toMatch(/export const fetchGlobalSwitches = \(\) => _get\('\/admin\/global-switches', \{ auth: true \}\);/);
    expect(pageSrc).toMatch(/globalSwitches = await fetchGlobalSwitches\(\);/);
    // Both mutators re-sync local state from the PATCH response so the
    // panel never drifts from the server's own post-write truth.
    expect(pageSrc).toMatch(/const updated = await updateGlobalSwitches\(\{ paper_trading_mode: next \}\);\s*\n\s*globalSwitches = updated;/);
  });

  // ── Expiry-close hold row (2026-10; lead-time inputs removed 2026-11-24,
  // finding #17) ──────────────────────────────────────────────────────
  // A review-hold boolean, danger-confirm-gated on the OFF/auto
  // direction, same as paper_trading_mode. The human-readable label is
  // the primary visible text (not the raw snake_case key) — the key is
  // kept as small secondary mono text, matching the task's "operator
  // confusion" complaint.

  test('expiry_close_hold_enabled row has an operator-facing label, a Held/Auto pill, and a flip button', () => {
    expect(pageSrc).toMatch(/<span>Hold expiry-close orders for review<\/span>/);
    expect(pageSrc).toMatch(/font-mono text-\[length:var\(--fs-2xs\)\] opacity-50">expiry_close_hold_enabled</);
    expect(pageSrc).toMatch(/globalSwitches\.expiry_close_hold_enabled \? 'HELD' : 'AUTO'/);
    expect(pageSrc).toMatch(/onclick=\{toggleExpiryCloseHold\}/);
  });

  test('template_exit_hold_enabled row no longer exists (2026-11 T3.4 — Bracket removed)', () => {
    // The removed key may still be named in a removal comment; what must be
    // gone is every UI/state reference to it.
    expect(pageSrc).not.toMatch(/Hold template exit GTTs after fill/);
    expect(pageSrc).not.toMatch(/globalSwitches\??\.template_exit_hold_enabled/);
    expect(pageSrc).not.toMatch(/toggleTemplateExitHold/);
  });

  test('expiry_close_hold_enabled carries an InfoHint explaining the ON default', () => {
    expect(pageSrc).toMatch(/InfoHint popup panel title="expiry_close_hold_enabled" text="ON \(default\) holds automated expiry-close orders/);
  });

  test('disabling expiry-close hold is danger-confirm-gated; enabling is not; resyncs the generic catalog', () => {
    const expiryFn = pageSrc.slice(
      pageSrc.indexOf('async function toggleExpiryCloseHold()'),
      pageSrc.indexOf('function _validLeadMinutes(')
    );
    expect(expiryFn).toMatch(/if \(!next\) \{/);
    expect(expiryFn).toMatch(/_globalSwitchConfirmRef\?\.ask\(\{/);
    expect(expiryFn).toMatch(/danger: true,/);
    expect(expiryFn).toMatch(/⚠ Expiry closes will fire automatically with no review\./);
    expect(expiryFn).toMatch(/await updateGlobalSwitches\(\{ expiry_close_hold_enabled: next \}\);/);
    // Mirrors saveDefaultAgentTradeMode's resync so the generic settings
    // catalog (same flag under its inverted hold.*_released storage key)
    // never drifts from this panel.
    expect(expiryFn).toMatch(/await load\(\);/);
  });

  // Lead-time save-handler and numeric-input tests removed (2026-11-24,
  // audit finding #17) — the feature they covered no longer exists.

  test('expiry_close_lead_minutes_mcx/nfo are gone from the page source', () => {
    // Matches real code usage only (bound attribute, function definition) —
    // not the explanatory removal comments this file's own source carries,
    // which legitimately still mention these retired names by string.
    expect(pageSrc).not.toMatch(/value=\{globalSwitches\?\.expiry_close_lead_minutes_mcx/);
    expect(pageSrc).not.toMatch(/value=\{globalSwitches\?\.expiry_close_lead_minutes_nfo/);
    expect(pageSrc).not.toMatch(/function _validLeadMinutes\(/);
    expect(pageSrc).not.toMatch(/async function saveExpiryCloseLeadMcx\(/);
    expect(pageSrc).not.toMatch(/async function saveExpiryCloseLeadNfo\(/);
  });
});

// ── Live browser — drives the real DOM against a mocked
// /api/admin/global-switches. The PATCH branch is ALWAYS fulfilled by the
// mock (never route.continue()) so a regression in the confirm-gate can
// never send a real PATCH that flips a shared dev/prod flag.
test.describe('admin/settings — Global Switches panel (live browser)', () => {
  const GET_BODY = {
    paper_trading_mode: true,
    default_agent_trade_mode: 'paper',
    expiry_close_hold_enabled: true,
    // template_exit_hold_enabled removed from the frontend panel (2026-11
    // T3.4) — the backend may still return it in the real response, but
    // the mock no longer needs to carry it since nothing reads it.
    // expiry_close_lead_minutes_mcx/nfo removed from the mock (2026-11-24,
    // audit finding #17) — the backend no longer returns these fields.
  };

  /** Navigates to the settings page and waits until the mocked GET
   *  /admin/global-switches has resolved. The page fetches global switches
   *  only AFTER the (unmocked) settings list resolves, so without this wait
   *  the flip buttons sit disabled on "…" until that slower call lands. */
  async function gotoSettings(page) {
    const switchesLoaded = page.waitForResponse((res) =>
      res.url().includes('/api/admin/global-switches') && res.request().method() === 'GET');
    await page.goto('/admin/settings', { waitUntil: 'domcontentloaded' });
    await switchesLoaded;
  }

  /** Grants manage_settings via a mocked whoami so the panel renders for any
   *  real test account (the shared dev account may lack the cap). Mirrors
   *  admin_mcp_author_token_draft.spec.js's mockWhoamiWithAuthorCap. */
  async function mockWhoamiWithSettingsCap(page) {
    await page.route('**/api/auth/whoami', (route) => route.fulfill({
      status: 200,
      contentType: 'application/json',
      body: JSON.stringify({
        username: 'rambo', role: 'admin', display_name: 'Test Operator',
        caps: ['manage_settings'],
      }),
    }));
  }

  /** Mocks GET (always GET_BODY merged with any override) and PATCH
   *  (always fulfilled locally — recorded into `patches`, never forwarded
   *  to the real backend) for /api/admin/global-switches. */
  async function mockGlobalSwitches(page, patches, getOverride = {}) {
    await page.route('**/api/admin/global-switches', async (route) => {
      if (route.request().method() === 'GET') {
        return route.fulfill({
          status: 200,
          contentType: 'application/json',
          body: JSON.stringify({ ...GET_BODY, ...getOverride }),
        });
      }
      const body = route.request().postDataJSON();
      patches.push(body);
      return route.fulfill({
        status: 200,
        contentType: 'application/json',
        body: JSON.stringify({ ...GET_BODY, ...getOverride, ...body }),
      });
    });
  }

  for (const row of [
    { toggleKey: 'expiry_close_hold_enabled', flipLabel: 'Hold expiry-close orders for review',
      dangerMsg: '⚠ Expiry closes will fire automatically with no review.' },
  ]) {
    test(`flipping "${row.flipLabel}" OFF opens the danger confirm modal before any PATCH fires; Cancel sends none, Confirm sends one`, async ({ page }) => {
      await loginAsAdmin(page);
      await mockWhoamiWithSettingsCap(page);

      /** @type {any[]} */
      const patches = [];
      await mockGlobalSwitches(page, patches);

      await gotoSettings(page);
      const label = page.locator('.settings-row', { hasText: row.flipLabel });
      await label.waitFor({ state: 'visible', timeout: 15000 });
      const flipBtn = label.getByRole('button', { name: /Flip to AUTO/ });
      await flipBtn.click();

      // Confirm modal must appear with the danger wording before any PATCH
      // request is allowed to fire.
      await expect(page.getByText(row.dangerMsg)).toBeVisible({ timeout: 5000 });
      expect(patches.length).toBe(0);

      // Cancel — no PATCH must fire.
      await page.getByRole('button', { name: 'Cancel' }).click();
      await expect(page.getByText(row.dangerMsg)).not.toBeVisible();
      expect(patches.length).toBe(0);

      // Re-open and Confirm — exactly one PATCH, flipping this key to false.
      await flipBtn.click();
      await expect(page.getByText(row.dangerMsg)).toBeVisible({ timeout: 5000 });
      await page.getByRole('button', { name: 'Disable hold' }).click();

      await expect.poll(() => patches.length).toBe(1);
      expect(patches[0]).toEqual({ [row.toggleKey]: false });
    });
  }

  test('turning a hold back ON needs no confirm and PATCHes immediately', async ({ page }) => {
    await loginAsAdmin(page);
    await mockWhoamiWithSettingsCap(page);

    /** @type {any[]} */
    const patches = [];
    await mockGlobalSwitches(page, patches, { expiry_close_hold_enabled: false });

    await gotoSettings(page);
    const label = page.locator('.settings-row', { hasText: 'Hold expiry-close orders for review' });
    await label.waitFor({ state: 'visible', timeout: 15000 });
    const flipBtn = label.getByRole('button', { name: /Flip to HELD/ });
    await flipBtn.click();

    // Safe direction — no confirm dialog, PATCH fires right away.
    await expect.poll(() => patches.length).toBe(1);
    expect(patches[0]).toEqual({ expiry_close_hold_enabled: true });
  });

  // Lead-time live-DOM tests removed (2026-11-24, audit finding #17) —
  // the numeric inputs they drove no longer exist on the page.

  // ── paper_trading_mode branch gating (Sprint 6, D1/OD-4b) ──────────
  // The toggle reads branch from the 'algoStatus' context, which the
  // layout derives from GET /api/charts/paper-status's `branch` field —
  // mock that endpoint (not global-switches) to control it.
  async function mockPaperStatusBranch(page, branch) {
    await page.route('**/api/charts/paper-status', async (route) => {
      await route.fulfill({
        status: 200,
        contentType: 'application/json',
        body: JSON.stringify({ enabled: false, open_order_count: 0, branch }),
      });
    });
  }

  test('on prod (branch=main) the paper_trading_mode button is disabled and shows the dev-only copy', async ({ page }) => {
    await loginAsAdmin(page);
    await mockWhoamiWithSettingsCap(page);

    const patches = [];
    await mockGlobalSwitches(page, patches);
    await mockPaperStatusBranch(page, 'main');

    await gotoSettings(page);
    const row = page.locator('.settings-row', { has: page.getByText('paper_trading_mode', { exact: true }) });
    await row.waitFor({ state: 'visible', timeout: 15000 });

    await row.locator('.info-btn').first().click();
    await expect(page.locator('.info-popout')).toContainText('Dev-only — prod uses the HALT toggle in the navbar instead.');
    const flipBtn = row.getByRole('button', { name: /Flip to/ });
    await expect(flipBtn).toBeDisabled();

    // Even a forced click (bypassing the disabled attribute) must never
    // fire a PATCH — the handler itself refuses on prod too.
    await flipBtn.click({ force: true }).catch(() => {});
    expect(patches.length).toBe(0);
  });

  test('on dev (branch=dev) the paper_trading_mode button stays enabled and PATCHes as before', async ({ page }) => {
    await loginAsAdmin(page);
    await mockWhoamiWithSettingsCap(page);

    const patches = [];
    await mockGlobalSwitches(page, patches);
    await mockPaperStatusBranch(page, 'dev');

    await gotoSettings(page);
    const row = page.locator('.settings-row', { has: page.getByText('paper_trading_mode', { exact: true }) });
    await row.waitFor({ state: 'visible', timeout: 15000 });

    const flipBtn = row.getByRole('button', { name: /Flip to/ });
    await expect(flipBtn).toBeEnabled();
    await flipBtn.click();

    await expect(page.getByText('Switch to LIVE (global)?')).toBeVisible({ timeout: 5000 });
    await page.getByRole('button', { name: 'Switch to LIVE' }).click();
    await expect.poll(() => patches.length).toBe(1);
    expect(patches[0]).toEqual({ paper_trading_mode: false });
  });

  test('MCX/NFO expiry-close lead-time inputs are gone from the live page', async ({ page }) => {
    await loginAsAdmin(page);
    await mockWhoamiWithSettingsCap(page);

    await mockGlobalSwitches(page, []);
    await gotoSettings(page);
    await page.locator('.settings-row', { hasText: 'Hold expiry-close orders for review' })
      .waitFor({ state: 'visible', timeout: 15000 });

    await expect(page.getByLabel('MCX expiry-close lead time (minutes)')).toHaveCount(0);
    await expect(page.getByLabel('NFO expiry-close lead time (minutes)')).toHaveCount(0);
  });
});
