/**
 * Frontend RBAC mirror.
 *
 * The backend (`backend/api/rbac.py`) is the authoritative source of
 * truth — every route's capability gate runs server-side and a UI
 * that hides a button is NOT a security boundary. This module exists
 * for two reasons:
 *
 *   1. UX. Hiding the "Manage brokers" nav item from a trader avoids
 *      a confusing 403 toast. Disabling the Submit button on the
 *      order ticket when the operator is in demo mode avoids a
 *      pointless round-trip.
 *
 *   2. Bootstrap. /api/auth/whoami returns `{ role, caps }` so the
 *      frontend doesn't have to re-implement the matrix. We surface
 *      that via a `$userCaps` derived store; consumer code calls
 *      `hasCap('cap_name')` instead of branching on role string.
 *
 * The matrix below is a FALLBACK used only when the whoami fetch
 * hasn't resolved yet (initial mount). It must stay in rough sync
 * with backend/api/rbac.py — but stale fallback is fine because the
 * server enforces the real check.
 */

import { derived, writable } from 'svelte/store';

/** Canonical assignable roles (matches backend ASSIGNABLE_ROLES). */
export const ASSIGNABLE_ROLES = /** @type {const} */ ([
  'designated', 'trader', 'risk', 'admin', 'partner',
]);

/** Sanity check + lowercase the role string. All five canonical roles
 *  are operator-domain words; there are no legacy aliases to map any
 *  more — the role-rename migration (Jun 2026) settled the DB on the
 *  canonical values and bumped token_version on every affected row to
 *  invalidate stale JWTs. */
export function normaliseRole(/** @type {string | null | undefined} */ role) {
  if (!role) return 'partner';
  return String(role).trim().toLowerCase();
}

/** Fallback capability map used while /whoami is in flight. Sync this
 *  loosely with backend/api/rbac.py::CAPS — staleness is acceptable
 *  because the server still rejects unauthorised mutations.
 */
const FALLBACK_CAPS = /** @type {Record<string, ReadonlyArray<string>>} */ ({
  // reads
  view_aggregate:           ['designated', 'trader', 'risk', 'admin', 'partner', 'demo'],
  view_all_books:           ['designated', 'trader', 'risk', 'admin', 'demo'],
  view_derivatives:         ['designated', 'trader', 'risk', 'demo'],
  view_strategies_catalog:  ['designated', 'trader', 'risk', 'partner', 'demo'],
  view_agents_catalog:      ['designated', 'trader', 'risk', 'admin', 'demo'],
  view_settings_readonly:   ['designated', 'risk', 'admin', 'demo'],
  view_audit:               ['designated', 'risk', 'admin'],
  view_users:               ['designated'],
  view_brokers:             ['designated', 'admin', 'risk'],
  view_research:            ['designated', 'trader', 'risk', 'demo'],
  use_research_chat:        ['designated'],
  view_pulse:               ['designated', 'trader', 'risk', 'admin', 'demo'],
  view_charts:              ['designated', 'trader', 'risk', 'admin', 'demo'],
  view_market_summary:      ['designated', 'trader', 'risk', 'admin', 'partner', 'demo'],
  // trading
  place_order:              ['designated', 'trader'],
  modify_order:             ['designated', 'trader'],
  cancel_order:             ['designated', 'trader'],
  // strategies + agents
  view_strategies:          ['designated', 'trader', 'risk', 'admin', 'partner', 'demo'],
  manage_own_strategies:    ['designated', 'trader'],
  reassign_strategies:      ['designated'],
  manage_own_agents:        ['designated', 'trader'],
  disable_any_agent:        ['designated', 'risk'],
  manage_grammar_tokens:    ['designated'],
  // risk / settings / brokers / users
  adjust_risk_floors:       ['designated', 'risk'],
  manage_settings:          ['designated'],
  view_exchange_schedule:   ['designated', 'trader', 'risk', 'admin', 'demo'],
  manage_exchange_schedule: ['designated'],
  view_hedge_proxies:       ['designated', 'trader', 'risk', 'admin', 'demo'],
  manage_hedge_proxies:     ['designated', 'trader'],
  manage_brokers:           ['designated', 'admin'],
  test_broker_connection:   ['designated', 'admin'],
  manage_users:             ['designated'],
  approve_users:            ['designated'],
  manage_admins:            ['designated'],
  impersonate:              ['designated'],
  manage_investor_tokens:   ['designated'],
  // sim / replay / lab
  // Mirrors backend/api/rbac.py::CAPS — 'demo' deliberately excluded from
  // both (Sprint 3, 2026-12-05): an anonymous caller could otherwise
  // start/stop/clear another operator's sim run and call /seed-live,
  // which makes a real broker call. 'admin' is present on run_simulator
  // only (backend grants it there, not on run_replay).
  run_simulator:            ['designated', 'trader', 'risk', 'admin'],
  run_replay:               ['designated', 'trader', 'risk'],
  manage_research_threads:  ['designated', 'trader'],
  mint_mcp_token:           ['designated'],
  export_reports:           ['designated', 'trader', 'risk', 'admin', 'partner'],
  view_nav:                 ['designated', 'trader', 'risk', 'admin', 'partner', 'demo'],
  trigger_nav_compute:      ['designated', 'admin'],
  use_mcp_tools:            ['designated', 'trader'],
});

/** Capabilities the local fallback matrix grants `role` — the same list a
 *  real /whoami returns for it, as far as the matrix is kept in sync.
 *  Used by the e2e `loginAsAdmin` fixture to mock /auth/whoami. */
export function capsForRole(/** @type {string} */ role) {
  const r = normaliseRole(role);
  return Object.keys(FALLBACK_CAPS).filter((c) => FALLBACK_CAPS[c].includes(r));
}

function fallbackHasCap(/** @type {string} */ role, /** @type {string} */ cap) {
  const r = normaliseRole(role);
  const allowed = FALLBACK_CAPS[cap];
  if (!allowed) return false;       // unknown cap → fail closed
  return allowed.includes(r);
}

// ── Reactive stores ─────────────────────────────────────────────────────

/** Current effective role (normalised). Bootstrap = 'demo' until /whoami
 *  responds; on dev / non-prod the bootstrap is 'partner' so dev pages
 *  that gate off caps don't show as "demo mode" before auth resolves. */
const _bootRole = (typeof window !== 'undefined'
  && (window.location?.hostname?.startsWith('dev.')
      || window.location?.hostname === 'localhost'
      || window.location?.hostname === '127.0.0.1'))
  ? 'partner'
  : 'demo';

export const userRole = writable(/** @type {string} */ (_bootRole));
export const userCaps = writable(/** @type {string[]} */ ([]));

/** Flips to true once bootstrapRBAC() settles (success or failure). Pages
 *  that gate on narrow caps (manage_settings, manage_brokers, etc.) should
 *  wait for this before rendering an access-denied panel — the initial
 *  userCaps=[] would otherwise trigger a false-negative during the brief
 *  whoami in-flight window and show a spurious "Access denied" banner to
 *  legitimately-authorised users. */
export const userCapsReady = writable(false);

/** Convenience derived — quick "is this demo?" check.  Most call sites
 *  should use hasCap() instead; this is for marketing-banner predicates. */
export const isDemo = derived(userRole, $r => normaliseRole($r) === 'demo');

/** Admin-class predicate — returns true for BOTH `admin` (operational
 *  support) AND `designated` (firm owner). Use this wherever a page or
 *  action requires admin-tier authority without distinguishing between
 *  the two tiers. For firm-owner-only gates (impersonate, manage_users,
 *  manage_settings, etc.) use hasCap() with the specific capability
 *  instead, since `admin` doesn't hold those caps.
 *
 *  Single source of truth: replaces any bare `role === 'admin'` checks
 *  in page guards and nav filters. */
export function isAdminClass(/** @type {string | null | undefined} */ role) {
  const r = normaliseRole(role);
  return r === 'admin' || r === 'designated';
}

/** Has-cap predicate. Prefers the freshly-fetched caps list from
 *  /whoami; falls back to the local matrix during the boot window. */
export function hasCap(/** @type {string} */ cap, /** @type {string[]|null} */ caps, /** @type {string|null} */ role) {
  if (caps && caps.length > 0) return caps.includes(cap);
  return fallbackHasCap(role || _bootRole, cap);
}

/** Reactive `hasCap` — useful in `class:disabled={!$has('place_order')}`
 *  expressions. Returns a function: hasFn => hasFn(capName) -> bool. */
export const has = derived(
  [userCaps, userRole],
  ([$caps, $role]) => (/** @type {string} */ cap) => hasCap(cap, $caps, $role),
);

/** Waits before re-asking /whoami after a failed or empty answer. */
const RETRY_MS = [1000, 4000, 10000];

/** Token the role/caps stores currently describe (undefined = none yet). */
let _token = /** @type {string | null | undefined} */ (undefined);

/** Resolve role + caps for one identity. Stops as soon as the token
 *  changes, so a late answer for the previous user is never applied. */
async function _resolve(/** @type {string | null} */ token, /** @type {any} */ user) {
  const switched = _token !== undefined;
  _token = token;
  const ownRole = token && user?.role ? normaliseRole(user.role) : _bootRole;
  // On a switch, drop the previous identity at once (pages are already
  // rendered). The first load waits for /whoami behind userCapsReady.
  if (switched) { userRole.set(ownRole); userCaps.set([]); }
  for (let attempt = 0; _token === token; attempt++) {
    let me = null;
    try {
      const { fetchWhoami } = await import('$lib/api');
      me = await fetchWhoami();   // null on the client-side timeout
    } catch { /* retried below; the server still enforces the real gate */ }
    if (_token !== token) return;
    // No usable answer: the signed-in role beats the anonymous boot role.
    userRole.set(me?.role ? normaliseRole(me.role) : ownRole);
    if (Array.isArray(me?.caps)) userCaps.set(me.caps);
    // Ready after the first answer, success or not, so pages waiting on it
    // render from the fallback matrix. Never reset: that would unmount them.
    userCapsReady.set(true);
    if (me?.role || attempt >= RETRY_MS.length) return;
    await new Promise((r) => setTimeout(r, RETRY_MS[attempt]));
  }
}

/** Call from a top-level layout so every page sees the resolved role.
 *  Subscribes once; role + caps follow every sign-in, sign-out and
 *  impersonation without a page reload. */
let _bootstrapped = false;
export async function bootstrapRBAC() {
  if (_bootstrapped) return;
  _bootstrapped = true;
  const { authStore } = await import('$lib/stores');
  authStore.subscribe((s) => {
    const token = s?.token || null;
    if (token !== _token) _resolve(token, s?.user);
  });
}
