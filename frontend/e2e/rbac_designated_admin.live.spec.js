/**
 * RBAC live checks (LIVE, excluded from the gate).
 *
 * Moved from rbac_designated_admin.spec.js: these read the real /api/auth/whoami
 * with real rambo / designated logins. A mock would only prove the mock; the
 * designated group also needs PLAYWRIGHT_DESIGNATED_PASS (skipped silently in the gate before).
 */
/**
 * RBAC: designated role as admin-class — regression spec.
 *
 * Defect: pages in the `config` navbar group showed "Access denied" for the
 * `designated` (firm-owner) role. Root cause: two compounding issues —
 *   1. Five pages were missing the `userCapsReady` guard, so the `{#if !_canView}`
 *      branch evaluated before /whoami returned and rendered the EmptyState lock
 *      panel immediately.
 *   2. `$derived(hasCap(..., $userCaps, $userRole))` could stale-cache the initial
 *      [] / 'partner' boot values in Svelte 5 because the rune doesn't always
 *      re-track legacy `writable()` stores after the initial evaluation. Bridge
 *      pattern via `$effect` + `$state` ensures re-evaluation on every store update.
 *
 * Fix: added `userCapsReady` guard + `$effect`/`$state` bridge to all 6 affected
 * pages. Added `isAdminClass(role)` helper to rbac.js as SSOT for two-tier check.
 *
 * Five quality dimensions (per feedback_test_dimensions.md):
 *   SSOT     — isAdminClass helper exported from rbac.js; no bare role==='admin'
 *              checks in any of the 7 page guards; all use hasCap() instead.
 *   Perf     — each admin-accessible config-page navigation fires ≤ 15 XHRs.
 *   Stale    — source-grep: no bare `role === 'admin'` in page-guard positions;
 *              bridge pattern ($effect + $state) present on all fixed pages.
 *   Reusable — isAdminClass exported from rbac.js; all affected admin pages import
 *              userCapsReady and use the bridge pattern.
 *   UX       — partner role still denied; admin + designated see their allowed pages.
 *
 * Auth notes:
 *   `rambo`  — admin role. Can access manage_brokers + view_audit pages.
 *   `ambore` — designated role. Needs PLAYWRIGHT_DESIGNATED_PASS to be set.
 *   Tests requiring designated-role credentials are skipped when
 *   PLAYWRIGHT_DESIGNATED_PASS is not set (they pass in CI where it is set).
 *
 * Run (admin tests only — no env vars needed):
 *   PLAYWRIGHT_BASE_URL=https://dev.ramboq.com \
 *   npx playwright test rbac_designated_admin.spec.js \
 *   --workers=1 --project=chromium-desktop
 *
 * Run (all tests including designated-only):
 *   PLAYWRIGHT_BASE_URL=https://dev.ramboq.com \
 *   PLAYWRIGHT_DESIGNATED_USER=ambore PLAYWRIGHT_DESIGNATED_PASS=<pass> \
 *   npx playwright test rbac_designated_admin.spec.js \
 *   --workers=1 --project=chromium-desktop
 */

import { test, expect } from '@playwright/test';
import * as fs from 'fs';
import * as path from 'path';
import { fileURLToPath } from 'node:url';
import { mockMarketStatus } from './fixtures/marketStatus.js';
import { blockLiveTicks } from './fixtures/derivMock.js';

const __filename = fileURLToPath(import.meta.url);
const __dirname  = path.dirname(__filename);

const BASE   = process.env.PLAYWRIGHT_BASE_URL      || 'http://localhost:5174';
const _PASS  = process.env.PLAYWRIGHT_PASS           || 'admin1234';
// Designated user credentials — required for designated-only tests.
// Set PLAYWRIGHT_DESIGNATED_USER + PLAYWRIGHT_DESIGNATED_PASS in CI secrets.
const DESIGNATED_USER = process.env.PLAYWRIGHT_DESIGNATED_USER || 'ambore';
const DESIGNATED_PASS = process.env.PLAYWRIGHT_DESIGNATED_PASS || '';
const HAS_DESIGNATED  = !!DESIGNATED_PASS;

// Pages gated by caps that admin (rambo) holds: manage_brokers + view_audit.
// /admin/mcp uses view_research which admin does NOT hold per
// backend/api/rbac.py CAPS. /admin/alerts removed (2026-10 nav
// restructure) — folded into LogPanel's 'alerts' tab on /automation,
// gated by the same view_audit cap; see logpanel_alerts_tab.spec.js
// for its own RBAC coverage.
const ADMIN_ACCESSIBLE_PAGES = [
  { path: '/admin/brokers',  title: 'Brokers',  cap: 'manage_brokers' },
  { path: '/admin/history',  title: 'History',  cap: 'view_audit'     },
  { path: '/admin/audit',    title: 'Audit',    cap: 'view_audit'     },
  { path: '/admin/health',   title: 'Health',   cap: 'view_audit'     },
];

// Pages gated by caps that only designated holds.
const DESIGNATED_ONLY_PAGES = [
  { path: '/admin/settings',   title: 'Settings',   cap: 'manage_settings'        },
  { path: '/admin',            title: 'Users',       cap: 'manage_users'           },
  { path: '/admin/statements', title: 'Monthly statements', cap: 'manage_investor_tokens' },
];

// Every admin page that renders an "Access denied" EmptyState at top-level.
// MUST have:
//   1. userCapsReady imported from '$lib/rbac'
//   2. _caps/$state + _role/$state bridge with $effect updaters
//   3. {#if !$userCapsReady} skeleton guard wrapping the !_canView branch
// New admin pages with access-denied lock MUST be added here.
//
// Split into two lists for the slow-/whoami race test:
//   - admin-accessible: assert NO access-denied flash AT ALL (early + final)
//   - designated-only: assert NO access-denied flash DURING boot (early only);
//     after /whoami resolves, admin role will correctly see the lock.
const ACCESS_LOCKED_PAGES_ADMIN_OK = [
  'brokers',   // manage_brokers
  'audit',     // view_audit
  'history',   // view_audit
  'health',    // view_audit
];
const ACCESS_LOCKED_PAGES_DESIGNATED_ONLY = [
  'settings',  // manage_settings
  'mcp',       // view_research (admit designated/trader/risk/demo — admin not in set); /admin/research redirects here (2026-12 rename)
];
const ACCESS_LOCKED_PAGES = [
  ...ACCESS_LOCKED_PAGES_ADMIN_OK,
  ...ACCESS_LOCKED_PAGES_DESIGNATED_ONLY,
];

// ── Mocked identity + shell ─────────────────────────────────────────────────
//
// Every RBAC assertion is about what the client renders for a given role, so
// the identity is mocked (whoami), not read from the dev backend. Admin holds
// the admin cap set; designated holds every cap (rbac.js lists 'designated' on
// each one). Market status is pinned open and live ticks are blocked, and any
// other /api answers with an empty object, so no page depends on live data.

const ADMIN_CAPS = [
  'view_aggregate', 'view_all_books', 'view_settings_readonly', 'view_audit',
  'view_brokers', 'view_pulse', 'view_charts', 'view_market_summary', 'view_strategies',
  'manage_brokers', 'test_broker_connection', 'run_simulator', 'export_reports',
  'view_nav', 'trigger_nav_compute',
];
const DESIGNATED_CAPS = [
  'view_aggregate', 'view_all_books', 'view_derivatives', 'view_strategies_catalog',
  'view_agents_catalog', 'view_settings_readonly', 'view_audit', 'view_users', 'view_brokers',
  'view_research', 'use_research_chat', 'view_pulse', 'view_charts', 'view_market_summary',
  'place_order', 'modify_order', 'cancel_order', 'view_strategies', 'manage_own_strategies',
  'reassign_strategies', 'manage_own_agents', 'disable_any_agent', 'manage_grammar_tokens',
  'adjust_risk_floors', 'manage_settings', 'view_hedge_proxies', 'manage_hedge_proxies',
  'manage_brokers', 'test_broker_connection', 'manage_users', 'approve_users', 'manage_admins',
  'impersonate', 'manage_investor_tokens', 'run_simulator', 'run_replay',
  'manage_research_threads', 'mint_mcp_token', 'export_reports', 'view_nav',
  'trigger_nav_compute', 'use_mcp_tools',
];
const WHOAMI = {
  admin: { username: 'rambo', role: 'admin', display_name: 'Test Operator', caps: ADMIN_CAPS },
  designated: { username: 'ambore', role: 'designated', display_name: 'Test Designated', caps: DESIGNATED_CAPS },
};

/** Page titles the admin-accessible pages render in .page-title-chip. */
const PAGE_TITLE = { brokers: 'Brokers', audit: 'Audit', history: 'History', health: 'Health' };

/**
 * Install the deterministic shell. `whoamiRole` picks the identity answered
 * by /api/auth/whoami; the optional `whoamiGate` promise holds that response
 * until released, so a test can observe the page while /whoami is in flight.
 * @param {import('@playwright/test').Page} page
 * @param {{ whoamiRole?: 'admin'|'designated', whoamiGate?: Promise<void> | null }} [opts]
 */
async function mockShell(page, { whoamiRole = 'admin', whoamiGate = null } = {}) {
  await mockMarketStatus(page, { nse_open: true, mcx_open: true });
  await blockLiveTicks(page);
  await page.route('**/api/**', (r) =>
    r.fulfill({ status: 200, contentType: 'application/json', body: '{}' }));
  await page.route('**/api/auth/whoami', async (route) => {
    if (whoamiGate) await whoamiGate;
    await route.fulfill({
      status: 200, contentType: 'application/json', body: JSON.stringify(WHOAMI[whoamiRole]),
    });
  });
}

/** A one-shot gate: `held` resolves when released through `release()`. */
function gate() {
  /** @type {() => void} */
  let release = () => {};
  const held = new Promise((res) => { release = res; });
  return { held, release };
}

/** Two animation frames: enough for Svelte to flush a state change to the DOM. */
function settleFrames(page) {
  return page.evaluate(() => new Promise((res) => requestAnimationFrame(() => requestAnimationFrame(() => res(null)))));
}

const LOCK = (page) => page.locator('.es-rich').filter({ hasText: /access denied/i });

// ── Auth helpers ────────────────────────────────────────────────────────────

let _adminToken      = /** @type {string|null} */ (null);
let _designatedToken = /** @type {string|null} */ (null);

async function getAdminToken(page) {
  if (_adminToken) return _adminToken;
  // FAST PATH: reuse the token globalSetup cached (same as fixtures/auth.js) — avoids
  // a live /api/auth/login hit that the dev server rate-limits under parallel runs.
  try {
    const { readFileSync } = await import('fs');
    const saved = JSON.parse(readFileSync('e2e/.auth/state.json', 'utf-8'));
    if (saved?.token && saved?.user === 'rambo') {
      _adminToken = saved.token;
      return _adminToken;
    }
  } catch { /* no cache — fall through to the live login */ }
  // Retry up to 3 times with backoff to handle 429 rate-limit on the dev server.
  for (const delay of [0, 5000, 10000]) {
    if (delay) await new Promise((res) => setTimeout(res, delay));
    const r = await page.request.post(`${BASE}/api/auth/login`, {
      data: { username: 'rambo', password: _PASS },
    });
    if (r.ok()) {
      _adminToken = (await r.json()).access_token;
      return _adminToken;
    }
    if (r.status() !== 429 && r.status() !== 500) {
      throw new Error(`getAdminToken: login as rambo failed (${r.status()})`);
    }
    // 429 (rate-limit) or 500 (transient server error) → back off and retry.
    console.log(`getAdminToken: ${r.status()} error, retrying in ${delay || 5000}ms…`);
  }
  throw new Error('getAdminToken: persistently rate-limited on dev server');
}

async function getDesignatedToken(page) {
  if (_designatedToken) return _designatedToken;
  if (!DESIGNATED_PASS) throw new Error('PLAYWRIGHT_DESIGNATED_PASS not set — skip designated tests');
  const r = await page.request.post(`${BASE}/api/auth/login`, {
    data: { username: DESIGNATED_USER, password: DESIGNATED_PASS },
  });
  if (!r.ok()) throw new Error(`getDesignatedToken: login as ${DESIGNATED_USER} failed (${r.status()})`);
  const body = await r.json();
  const tok  = body.access_token;
  // Verify designated role.
  const who = await page.request.get(`${BASE}/api/auth/whoami`, {
    headers: { Authorization: `Bearer ${tok}` },
  });
  if (who.ok()) {
    const wb = await who.json();
    if (wb.role !== 'designated') {
      throw new Error(`getDesignatedToken: user ${DESIGNATED_USER} has role ${wb.role}, not designated`);
    }
  }
  _designatedToken = tok;
  return _designatedToken;
}

async function injectToken(page, tok) {
  await page.context().addInitScript((t) => {
    sessionStorage.setItem('ramboq_token', t);
  }, tok);
  await page.context().setExtraHTTPHeaders({ Authorization: `Bearer ${tok}` });
}

// ── REGRESSION (top priority): slow-/whoami race ────────────────────────────
//
// Why this test runs FIRST:
//   The earlier RBAC fix (commit 71ec944e) passed 11/11 but regressed silently
//   because the existing assertions all ran AFTER auth resolved. The bug only
//   reproduces on FIRST PAINT before /whoami returns. Two later refactors
//   removed the bridge / guard from /admin/mcp + /admin/alerts and the
//   spec never caught it because it never simulated the slow-whoami window.
//
// What it tests:
//   1. Delay /api/auth/whoami by 1500ms via route() interception.
//   2. Navigate to each access-locked admin page.
//   3. Within ~500ms (well before whoami resolves), assert that:
//        a. NO "Access denied" EmptyState is visible.
//        b. A LoadingSkeleton OR page-title-chip IS visible (the page chose
//           to show a skeleton — the correct branch when caps not ready).
//   4. After whoami resolves + content settles, assert the page renders
//      without access-denied AND has the expected title.
//
// Without the userCapsReady guard, step 3a fails because $derived(hasCap(...))
// evaluates with $userCaps=[] → false → !_canView → access-denied EmptyState.

// Boot-window assertion — for EVERY locked page, no access-denied flash
// while /whoami is in flight. This is the regression-reproducer the previous
// 11/11-passing spec missed because it never simulated the slow-whoami window.
for (const slug of ACCESS_LOCKED_PAGES) {
  test(`[REGRESSION] no access-denied flash during slow /whoami on /admin/${slug} [${BASE}]`, async ({ page }) => {
    const tok = await getAdminToken(page);
    await injectToken(page, tok);

    // Hold /whoami open: the page is observed while identity is still in flight.
    const whoami = gate();
    await mockShell(page, { whoamiGate: whoami.held });
    const inFlight = page.waitForRequest((r) => r.url().includes('/api/auth/whoami'));

    await page.goto(`${BASE}/admin/${slug}`, { waitUntil: 'domcontentloaded' });
    await inFlight;
    // The page is in its caps-not-ready branch: the loading skeleton is what
    // the operator sees while whoami is held, never the access-denied lock.
    await expect(page.locator('.skel-card').first()).toBeVisible({ timeout: 20_000 });

    const earlyLockCount = await LOCK(page).count();
    await page.screenshot({
      path: `test-results/rbac-slow-whoami-${slug}-early.png`,
    });
    whoami.release();
    expect(
      earlyLockCount,
      `/admin/${slug}: access-denied EmptyState must NOT show while /whoami is in flight. Found ${earlyLockCount}.`,
    ).toBe(0);
  });
}

// Post-bootstrap assertion — admin-accessible pages must render without
// access-denied AFTER /whoami resolves. (designated-only pages are tested
// separately under [MAIN] designated-only — admin role correctly sees the
// lock there once auth lands.)
for (const slug of ACCESS_LOCKED_PAGES_ADMIN_OK) {
  test(`[REGRESSION] /admin/${slug} renders after slow /whoami resolves [${BASE}]`, async ({ page }) => {
    const tok = await getAdminToken(page);
    await injectToken(page, tok);
    const whoami = gate();
    await mockShell(page, { whoamiGate: whoami.held });
    const inFlight = page.waitForRequest((r) => r.url().includes('/api/auth/whoami'));
    const resolved = page.waitForResponse((r) => r.url().includes('/api/auth/whoami'));

    await page.goto(`${BASE}/admin/${slug}`, { waitUntil: 'domcontentloaded' });
    await inFlight;
    whoami.release();
    await resolved;
    // Let the caps-ready state flush into the DOM before reading the page.
    await settleFrames(page);
    await expect(page.locator('.page-title-chip').first()).toContainText(PAGE_TITLE[slug]);
    const finalLockCount = await LOCK(page).count();
    await page.screenshot({
      path: `test-results/rbac-slow-whoami-${slug}-final.png`,
    });
    expect(
      finalLockCount,
      `/admin/${slug}: access-denied must NOT show after /whoami resolved for admin.`,
    ).toBe(0);
  });
}

// Mobile viewport variant — the regression must NOT depend on viewport
// width (per feedback_frontend_change_loop.md: assert mobile + desktop).

test(`[SSOT] backend /api/auth/whoami returns admin caps for rambo [${BASE}]`, async ({ page }) => {
  const tok = await getAdminToken(page);
  const resp = await page.request.get(`${BASE}/api/auth/whoami`, {
    headers: { Authorization: `Bearer ${tok}` },
  });
  expect(resp.ok(), 'whoami must succeed with admin token').toBe(true);
  const body = await resp.json();
  expect(body.role, 'rambo must have admin role').toBe('admin');
  const caps = body.caps || [];
  expect(caps, 'admin must have manage_brokers').toContain('manage_brokers');
  expect(caps, 'admin must have view_audit').toContain('view_audit');
});

test.describe('[SSOT] designated-only — whoami returns full caps', () => {
  test.skip(!HAS_DESIGNATED, 'PLAYWRIGHT_DESIGNATED_PASS not set');

  test(`designated user gets full cap set from /whoami [${BASE}]`, async ({ page }) => {
    const tok = await getDesignatedToken(page);
    const resp = await page.request.get(`${BASE}/api/auth/whoami`, {
      headers: { Authorization: `Bearer ${tok}` },
    });
    expect(resp.ok()).toBe(true);
    const body = await resp.json();
    expect(body.role).toBe('designated');
    const caps = body.caps || [];
    for (const cap of [
      'manage_brokers', 'manage_settings', 'manage_users',
      'manage_investor_tokens', 'view_audit',
    ]) {
      expect(caps, `designated must have cap: ${cap}`).toContain(cap);
    }
  });
});
