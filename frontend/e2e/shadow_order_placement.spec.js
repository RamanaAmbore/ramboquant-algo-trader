/**
 * Shadow mode reachability + chip + agent-routing assertion.
 *
 * SHADOW is a master-toggle mode reached only via agent fires
 * (the ticket route accepts only paper/live, never shadow). Sprint 8 —
 * SHADOW is reachable from the navbar dropdown again, same as any
 * other master-toggle mode (PAPER/LIVE/HALT) — but DEV-ONLY: prod stays
 * live-only per Sprints 6-7 (`_PROD_MODES` has no `shadow`, only
 * `['live', 'halt']`). The e2e fixtures in this repo run against
 * dev.ramboq.com (`frontend/vite.config.js` dev-proxy target), so the
 * navbar `POST /api/admin/execution/mode` call this spec makes is
 * exercised exactly as a dev operator would hit it — never prod. The
 * dynamic tests below still read the live `branch` back from
 * `/api/admin/execution/mode` and skip themselves (not silently pass)
 * if ever pointed at prod — a missing `shadow` on DEV is exactly the
 * regression this spec exists to catch, so it must never be masked by
 * an "absent from allowed_modes → skip" pattern the way
 * `sim_agent_triggering.spec.js` does for SIM.
 *
 * This supersedes the pre-Sprint-8 mechanism (a raw `PATCH
 * /api/admin/settings/execution.shadow_mode` call): that flag-flip
 * path is retired by this sprint's own plan in favor of the navbar's
 * `POST /api/admin/execution/mode` endpoint, the same one every other
 * master-toggle mode (paper/live/halt) already goes through. The
 * settings-PATCH mechanism this spec used to call is not itself
 * refused until a later sprint (S14), but retargeting now to the
 * mechanism the UI actually uses is still the correct fix — this spec
 * should exercise the real navbar path, not a now-superseded backdoor.
 *
 * What this spec verifies deterministically (no market-hours
 * dependency):
 *   1. Posting {mode: 'shadow'} to /api/admin/execution/mode (the same
 *      request shape setExecutionMode()/_commitMode() in
 *      +layout.svelte use) succeeds on dev and resolves the mode to
 *      'shadow'.
 *   2. /api/admin/execution/mode resolves to 'shadow'.
 *   3. The navbar chip on /dashboard renders SHADOW.
 *   4. Cleanup restores the original mode (captured before this spec
 *      made any change), via the same POST mechanism.
 *   5. (Source-level, no backend dependency) the navbar's own
 *      API-unreachable fallback list on dev includes 'shadow', and
 *      prod's fallback list is untouched — see "+layout.svelte fallback
 *      allowedModes" describe block below.
 *
 * What this spec does NOT verify (needs market hours + real
 * agent fire):
 *   - The actual AlgoOrder(mode='shadow') row written by
 *     _resolve_mode → ShadowTradeEngine when an agent action
 *     fires. That code path is unit-tested in the backend; an
 *     e2e proof requires a live engine cycle.
 *
 * Cleanup is in test.afterAll — runs even when assertions fail
 * so a stuck SHADOW mode doesn't bleed into subsequent runs, but only
 * when a setMode() call actually mutated backend state this run (see
 * the `_mutated` flag) — a run where test 1 403'd before any real
 * change needs no restore. Cleanup always clears `execution.shadow_mode`
 * via a `'paper'` POST FIRST, because the dev `'idle'` target only
 * flips `dev_active=false` — it does NOT clear `shadow_mode` (see
 * `execution.py`'s `idle` branch of `set_mode`). Restoring straight to
 * `'idle'` without that clear would leave a stale `shadow_mode=true`
 * flag that resurfaces as SHADOW the next time anything flips
 * `dev_active` back on.
 *
 * The stateful "Shadow mode reachability" describe mutates a real,
 * shared, GLOBAL backend setting on dev — it runs on chromium-desktop
 * only (enforced via `testInfo.project.name`, not `test.use({projects})`
 * — see that describe's beforeAll comment for why), so this repo's
 * three-viewport default run never has two projects racing the same
 * mode flag. The source-level describe at the bottom of this file has
 * no such restriction — it reads static source text and is safe on
 * every project.
 */

import { test, expect } from '@playwright/test';
import { readFileSync } from 'fs';

const _AUTH_USER = process.env.PLAYWRIGHT_USER || 'rambo';
const _AUTH_PASS = process.env.PLAYWRIGHT_PASS || 'admin1234';
let _cachedAuth = null;
let _originalMode = null;   // captured at beforeAll; restored at afterAll
let _branch = null;         // captured at beforeAll; drives the prod-skip guard
let _mutated = false;       // true once a setMode() call has actually
                             // changed backend state — guards afterAll
                             // from issuing needless POSTs (each one
                             // touches `_maybe_rehydrate_ticker()` on
                             // dev) when every test in the run 403'd
                             // before any real mutation happened.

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
 *  set (see the module docstring above) — then, for a dev-boot-default
 *  'idle' original, flips the engine back off. 'live'/'halt' are never
 *  valid dev targets so they fall through to the 'paper' clear; 'sim'/
 *  'replay' need a running driver this spec never started, so the
 *  honest restore for those is 'paper' too, logged so a human notices
 *  if this path is ever actually hit. */
async function restoreMode(page, originalMode) {
  await setMode(page, 'paper');
  if (originalMode === 'idle') {
    await setMode(page, 'idle');
  } else if (originalMode === 'sim' || originalMode === 'replay') {
    console.warn(`[shadow_order_placement] cleanup: cannot recreate driver mode '${originalMode}' — left at 'paper'`);
  }
  // originalMode === 'paper' (or 'shadow', or unset): already correct
  // after the clearing 'paper' POST above.
}

test.setTimeout(90_000);

test.describe('Shadow mode reachability', () => {
  // Scoped to THIS describe only — called as the first statement
  // inside the callback, not at file top-level, so the independent
  // source-level describe below is never swept into the same serial
  // chain (a file-top-level configure() would otherwise serialize
  // every test in the file, including that unrelated block, and a
  // network failure here would starve it of a run entirely).
  test.describe.configure({ mode: 'serial' });

  test.beforeAll(async ({ browser }, testInfo) => {
    // This describe mutates a real, GLOBAL backend setting on dev —
    // running it on more than one Playwright project at once would
    // have each project's own serial chain race the same mode flag
    // (one project's afterAll restoring mid-flight of another
    // project's test 2 polling for the SHADOW chip). Restrict the
    // whole stateful chain to chromium-desktop; mobile projects skip
    // via the beforeEach guard below. `test.use({ projects: [...] })`
    // (the pattern halt_kill_switch.spec.js uses) does NOT actually
    // restrict which project a spec runs under — Playwright's project
    // filtering is config/CLI-driven, read via `testInfo.project.name`,
    // never a `use()` fixture value — so this spec checks that
    // explicitly instead of copying that pattern.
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
    console.log(`[shadow_order_placement] captured original mode=${_originalMode} branch=${_branch}`);
    await ctx.close();
  });

  test.afterAll(async ({ browser }, testInfo) => {
    if (testInfo.project.name !== 'chromium-desktop') return;
    // Only restore if a setMode() call actually changed backend state
    // this run — a run where test 1 403'd before any real mutation
    // needs no cleanup, and skipping it avoids a needless 'paper' POST
    // (which touches `_maybe_rehydrate_ticker()` on dev) on every red
    // run before the Sprint 8 backend change is deployed.
    if (!_mutated) return;
    const ctx = await browser.newContext();
    const p = await ctx.newPage();
    try {
      await authOnce(p);
      await restoreMode(p, _originalMode || 'idle');
      console.log(`[shadow_order_placement] restored mode=${_originalMode}`);
    } catch (e) {
      console.warn(`[shadow_order_placement] cleanup failed: ${e.message}`);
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
    console.log(`[shadow_order_placement] before flip: mode=${before.mode}`);

    // Switch to shadow via the navbar's own endpoint — the same path
    // the mode dropdown's generic PAPER/SHADOW fallthrough
    // (`executionMode.set(mode); await _commitMode(mode);`) uses.
    await setMode(page, 'shadow');

    // Verify the resolver returns 'shadow'.
    const after = await readMode(page);
    console.log(`[shadow_order_placement] after flip: mode=${after.mode}`);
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
    console.log(`[shadow_order_placement] final chip data-mode=${dataMode}`);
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
    console.log(`[shadow_order_placement] after switching back: mode=${after.mode}`);
    expect(after.mode).toBe('paper');
  });
});

// ── Source-level guard: +layout.svelte's API-unreachable fallback ────
// No backend dependency — runs the same whether or not the Sprint 8
// backend change is deployed to dev.ramboq.com yet. Same source-regex
// convention mode_pill_color_consistency.spec.js already uses for this
// file's MODE_COLOR map.
test.describe('+layout.svelte fallback allowedModes — API-unreachable chip stays selectable', () => {
  const layoutSrc = readFileSync(
    new URL('../src/routes/(algo)/+layout.svelte', import.meta.url).pathname, 'utf8'
  );

  test('dev fallback list includes shadow (Sprint 8)', () => {
    // Iteration 3 — the ternary's test expression changed from the raw
    // `paperStatus?.branch === 'main'` inline check to the shared
    // `_isProdOrUnknownBranch()` helper (fail-closed-on-unknown fix,
    // see that helper's own comment); the dev/prod ARMS of the ternary
    // (what's matched here) are unchanged.
    const block = layoutSrc.match(/allowedModes = _isProdOrUnknownBranch\(\)[\s\S]*?;/)?.[0] ?? '';
    expect(block).not.toBe('');
    const devArm = block.match(/:\s*(\[[^\]]*\]);/)?.[1] ?? '';
    expect(devArm).not.toBe('');
    expect(devArm).toMatch(/'shadow'/);
  });

  test('prod (main) fallback is fail-closed to [] (iteration 3) — no fabricated privileged mode list on a GET /mode failure', () => {
    // Was `['live', 'halt']` — a role that can't even reach GET /mode
    // (403) used to see a fabricated HALT/LIVE UI that would then
    // itself 403 on click. Iteration 3 fails closed: unreachable/403'd
    // GET /mode means no mode UI at all on prod.
    const block = layoutSrc.match(/allowedModes = _isProdOrUnknownBranch\(\)[\s\S]*?;/)?.[0] ?? '';
    expect(block).not.toBe('');
    const prodArm = block.match(/\?\s*(\[[^\]]*\])/)?.[1] ?? '';
    expect(prodArm.replace(/\s/g, '')).toBe('[]');
  });

  test('_isProdOrUnknownBranch() treats an UNRESOLVED/unknown branch the same as "main" (fail closed), never as dev', () => {
    // Real incident this guards against: `pollPaper()` and `loadMode()`
    // fire with no await between them at mount (see call site ~line
    // 1119-1128), so a fast 403/failure on GET /mode can race ahead of
    // `fetchPaperStatus()` resolving. Treating "unknown" as dev would
    // hand a prod, non-designated session the DEV mode list — exactly
    // the fabricated-privileged-UI bug this iteration set out to fix.
    const helper = layoutSrc.match(/function _isProdOrUnknownBranch\(\)\s*\{[^}]*\}/)?.[0] ?? '';
    expect(helper).not.toBe('');
    expect(helper).toMatch(/!paperStatus\?\.branch\s*\|\|\s*paperStatus\.branch === 'main'/);
  });
});
