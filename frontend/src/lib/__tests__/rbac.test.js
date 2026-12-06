/**
 * rbac.test.js — frontend/backend RBAC role-list drift guard.
 *
 * Sprint 31 (2026-12-06): `frontend/src/lib/rbac.js`'s FALLBACK_CAPS matrix
 * is explicitly a cosmetic UI-gating mirror of the real, authoritative
 * `backend/api/rbac.py::CAPS` — the backend enforces every capability
 * server-side, so a drifted frontend entry only shows a control that then
 * 401s/403s when clicked (or, worse, hides one a role actually has). This
 * file hardcodes the backend's CURRENT real role lists for `run_simulator`
 * and `run_replay` (read directly from backend/api/rbac.py as of this
 * sprint) as the expected value, so a future backend change to either list
 * that isn't mirrored here fails loudly instead of drifting silently —
 * same "keep two files in sync" spirit as
 * agentsEventAgentsRoundTrip.test.js's fixture-vs-backend guard.
 *
 * Exercises the real exported `hasCap()` (with caps=null, forcing the
 * FALLBACK_CAPS path) rather than reaching into an unexported internal,
 * so this test breaks the same way a real boot-window UI decision would.
 */
import { describe, it, expect } from 'vitest';
import { hasCap } from '$lib/rbac.js';

// Backend source of truth, as of 2026-12-06:
//   backend/api/rbac.py — CAPS["run_simulator"] / CAPS["run_replay"]
//     "run_simulator": frozenset({"designated", "trader", "risk", "admin"}),
//     "run_replay":    frozenset({"designated", "trader", "risk"}),
const BACKEND_ROLE_LISTS = {
  run_simulator: ['designated', 'trader', 'risk', 'admin'],
  run_replay: ['designated', 'trader', 'risk'],
};

// Every role FALLBACK_CAPS could plausibly be asked about (ASSIGNABLE_ROLES
// plus 'demo', which is a real bootstrap/anonymous role, not assignable).
const ALL_ROLES = ['designated', 'trader', 'risk', 'admin', 'partner', 'demo'];

describe('rbac.js FALLBACK_CAPS mirrors backend/api/rbac.py::CAPS', () => {
  for (const [cap, expectedRoles] of Object.entries(BACKEND_ROLE_LISTS)) {
    it(`${cap} — frontend fallback grants exactly the backend's role set`, () => {
      const expectedSet = new Set(expectedRoles);
      for (const role of ALL_ROLES) {
        const got = hasCap(cap, null, role);
        const want = expectedSet.has(role);
        expect(got, `hasCap('${cap}', null, '${role}') should be ${want}`).toBe(want);
      }
    });
  }

  it('run_simulator and run_replay disagree on demo and admin exactly as the backend does', () => {
    // demo: excluded from both (Sprint 3, 2026-12-05 security fix)
    expect(hasCap('run_simulator', null, 'demo')).toBe(false);
    expect(hasCap('run_replay', null, 'demo')).toBe(false);
    // admin: granted on run_simulator only
    expect(hasCap('run_simulator', null, 'admin')).toBe(true);
    expect(hasCap('run_replay', null, 'admin')).toBe(false);
  });
});
