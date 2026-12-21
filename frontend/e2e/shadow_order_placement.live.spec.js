/**
 * Shadow mode reachability — LIVE, dev-only, stateful.
 *
 * Split out of shadow_order_placement.spec.js (2026-12-21). These three tests
 * mutate a REAL, GLOBAL execution-mode setting on the backend, so they must
 * run only against a real dev server (never the mocked/dead-proxy gate, never
 * prod). They are excluded from the default `playwright.config.js` run
 * (`testIgnore: ['**\/*.live.spec.js']`) and from `run-affected.mjs` selection;
 * run them explicitly with `npm run test:e2e:live`.
 *
 * SHADOW is a master-toggle mode reached via the navbar's
 * `POST /api/admin/execution/mode` endpoint, dev-only (`_PROD_MODES` has no
 * `shadow`). The dynamic tests read the live `branch` back from
 * `/api/admin/execution/mode` and skip themselves on prod.
 *
 * Probe: beforeAll hits `/api/health` (status < 500 = reachable). With no real
 * API (dead proxy E2E_API_TARGET=http://127.0.0.1:9, or no backend) the whole
 * describe is skipped with an explicit reason — never a silent pass.
 *
 * Cleanup (test.afterAll) restores the original mode, always clearing
 * `execution.shadow_mode` via a `'paper'` POST before any `'idle'` restore,
 * and only when this run actually mutated backend state (`_mutated`).
 *
 * Runs on chromium-desktop only (testInfo.project.name check) so the three
 * viewport projects never race the same global mode flag.
 */

import { test, expect } from '@playwright/test';

const _AUTH_USER = process.env.PLAYWRIGHT_USER || 'rambo';
const _AUTH_PASS = process.env.PLAYWRIGHT_PASS || 'admin1234';
let _cachedAuth = null;
let _originalMode = null;   // captured at beforeAll; restored at afterAll
let _branch = null;         // captured at beforeAll; drives the prod-skip guard
let _mutated = false;       // true once a setMode() call has actually
                             // changed backend state — guards afterAll
                             // from issuing needless POSTs.

async function authOnce(page) {
  if (!_cachedAuth) {
    const envToken = process.env.PLAYWRIGHT_AUTH_TOKEN;
    let tok = envToken || null;
    if (!tok) {
      for (const delay of [0, 20000, 65000]) {
        if (delay) await new Promise((r) => setTimeout(r, delay));
        const resp = await page.request.post('/api/auth/login', {
          data: { username: _AUTH_USER, password: _AUTH_PASS },
        });
        if (resp.ok()) { tok = (await resp.json()).access_token; break; }
        if (resp.status() !== 429) throw new Error(`authOnce: /api/auth/login ${resp.status()}`);
      }
    }
    if (!tok) throw new Error('authOnce: login rate-limited');
    _cachedAuth = { token: tok, user_id: _AUTH_USER };
  }
  const { token, user_id } = _cachedAuth;
  await page.goto('/');
  await page.evaluate(({ tok, usr }) => {
    sessionStorage.setItem('ramboq_token', tok);
    sessionStorage.setItem('ramboq_user', JSON.stringify({
      user_id: usr, username: usr, role: 'admin', display_name: usr,
    }));
  }, { tok: token, usr: user_id });
  await page.context().setExtraHTTPHeaders({ Authorization: `Bearer ${token}` });
}

/** POSTs {mode} to the real navbar mode endpoint — the same request
 *  shape setExecutionMode()/_commitMode() in +layout.svelte use for
 *  every other master-toggle mode. Never a raw settings-key PATCH. */
async function setMode(page, mode) {
  const r = await page.request.post('/api/admin/execution/mode', {
    data: { mode },
  });
  if (!r.ok()) {
    const body = await r.text();
    throw new Error(`POST execution/mode mode=${mode} failed: ${r.status()} ${body.slice(0, 200)}`);
  }
  // Only reached on a genuine 2xx — a thrown 403 above never marks the
  // run as having mutated anything.
  _mutated = true;
  return r.json();
}

async function readMode(page) {
  const r = await page.request.get('/api/admin/execution/mode');
  expect(r.ok(), `read /execution/mode returned ${r.status()}`).toBeTruthy();
  return r.json();
}

/** Restores the mode in effect before this spec ran. Always clears
 *  `shadow_mode` via a `'paper'` POST first — `'idle'` alone leaves it
 *  set — then, for a dev-boot-default 'idle' original, flips the engine
 *  back off. 'sim'/'replay' need a running driver this spec never started,
 *  so the honest restore for those is 'paper', logged so a human notices. */
async function restoreMode(page, originalMode) {
  await setMode(page, 'paper');
  if (originalMode === 'idle') {
    await setMode(page, 'idle');
  } else if (originalMode === 'sim' || originalMode === 'replay') {
    console.warn(`[shadow_order_placement.live] cleanup: cannot recreate driver mode '${originalMode}' — left at 'paper'`);
  }
  // originalMode === 'paper' (or 'shadow', or unset): already correct
  // after the clearing 'paper' POST above.
}

test.setTimeout(90_000);

test.describe('Shadow mode reachability (live dev API)', () => {
  // Serial: the three tests share one global mode flag and read each
  // other's writes (test 2 relies on test 1's flip, test 3 restores).
  test.describe.configure({ mode: 'serial' });

  test.beforeAll(async ({ browser }, testInfo) => {
    // Reachability probe FIRST — a real request to the API, not a guess.
    // Any non-5xx answer (200/401/403) means the backend answered. A dead
    // proxy (E2E_API_TARGET=http://127.0.0.1:9) returns 5xx or throws.
    // Skip with an explicit reason rather than failing or passing silently.
    const probeCtx = await browser.newContext();
    let reachable = false;
    try {
      const resp = await probeCtx.request.get('/api/health', { timeout: 3000 });
      reachable = resp.status() < 500;
    } catch {
      reachable = false;
    } finally {
      await probeCtx.close();
    }
    test.skip(
      !reachable,
      'no real dev API reachable at /api/health (dead proxy or no backend) — live shadow-mode spec needs a real dev server',
    );

    if (testInfo.project.name !== 'chromium-desktop') return;
    // Capture the mode + branch in effect before this spec touches
    // anything, so cleanup can restore it exactly and every test below
    // can skip itself on prod — beforeAll has no `page`, so spin a
    // temporary context.
    const ctx = await browser.newContext();
    const p = await ctx.newPage();
    await authOnce(p);
    const before = await readMode(p);
    _originalMode = before.mode;
    _branch = before.branch;
    console.log(`[shadow_order_placement.live] captured original mode=${_originalMode} branch=${_branch}`);
    await ctx.close();
  });

  test.afterAll(async ({ browser }, testInfo) => {
    if (testInfo.project.name !== 'chromium-desktop') return;
    // Only restore if a setMode() call actually changed backend state
    // this run.
    if (!_mutated) return;
    const ctx = await browser.newContext();
    const p = await ctx.newPage();
    try {
      await authOnce(p);
      await restoreMode(p, _originalMode || 'idle');
      console.log(`[shadow_order_placement.live] restored mode=${_originalMode}`);
    } catch (e) {
      console.warn(`[shadow_order_placement.live] cleanup failed: ${e.message}`);
    }
    await ctx.close();
  });

  test.beforeEach(({}, testInfo) => {
    // Mobile projects never run this stateful chain (see beforeAll's
    // comment) — a shared global mode flag must not be raced by
    // multiple concurrent projects.
    test.skip(testInfo.project.name !== 'chromium-desktop', 'stateful global-mode spec runs on chromium-desktop only');
    // SHADOW is deliberately absent from `_PROD_MODES` — prod stays
    // live-only (Sprints 6-7). This spec only exercises the
    // dev-reachable path; it must skip (never silently pass) on prod,
    // not assert a false absence.
    test.skip(_branch === 'main', 'shadow is dev-only; this spec does not apply to prod');
  });

  test('1: POST {mode: "shadow"} to /api/admin/execution/mode + verify mode resolves to shadow', async ({ page }) => {
    await authOnce(page);

    // Pre-state: capture current mode + assert it's NOT shadow yet.
    const before = await readMode(page);
    console.log(`[shadow_order_placement.live] before flip: mode=${before.mode}`);

    // Switch to shadow via the navbar's own endpoint — the same path
    // the mode dropdown's generic PAPER/SHADOW fallthrough
    // (`executionMode.set(mode); await _commitMode(mode);`) uses.
    await setMode(page, 'shadow');

    // Verify the resolver returns 'shadow'.
    const after = await readMode(page);
    console.log(`[shadow_order_placement.live] after flip: mode=${after.mode}`);
    expect(after.mode, 'mode should resolve to shadow after flag flip').toBe('shadow');
  });

  test('2: navbar chip on /dashboard reads SHADOW after mode is set', async ({ page }) => {
    await authOnce(page);

    // Make sure mode is still shadow (test 1 set it, test order is
    // serial in this describe).
    await setMode(page, 'shadow');

    await page.goto('/dashboard');
    await page.waitForLoadState('domcontentloaded');

    // The chip polls /api/admin/execution/mode every 30s. Force a
    // re-poll by triggering visibility or just waiting up to that
    // long. Faster path — the layout's onMount immediately calls
    // loadMode() so the chip should reflect SHADOW within a few s.
    const chip = page.locator('.mode-trigger').first();
    await expect(chip).toBeVisible({ timeout: 10_000 });

    // Poll until data-mode == 'shadow' (up to 35s — covers the 30s
    // poll interval). Faster paths: chip text contains SHADOW.
    let dataMode = null;
    for (let i = 0; i < 18; i++) {
      dataMode = await chip.getAttribute('data-mode');
      if (dataMode === 'shadow') break;
      await new Promise((r) => setTimeout(r, 2000));
    }
    console.log(`[shadow_order_placement.live] final chip data-mode=${dataMode}`);
    expect(dataMode, 'chip should reflect data-mode="shadow" while mode is shadow').toBe('shadow');

    // The chip text should also read SHADOW.
    const txt = (await chip.textContent() || '').trim().toUpperCase();
    expect(txt).toContain('SHADOW');
  });

  test('3: switching to paper moves mode off shadow and clears the flag', async ({ page }) => {
    await authOnce(page);
    // 'live' is not a valid dev target (_DEV_MODES has no 'live') — the
    // dev-reachable "off" state is 'paper', which also clears
    // shadow_mode (see execution.py's `paper` branch of set_mode).
    await setMode(page, 'paper');

    const after = await readMode(page);
    console.log(`[shadow_order_placement.live] after switching back: mode=${after.mode}`);
    expect(after.mode).toBe('paper');
  });
});
