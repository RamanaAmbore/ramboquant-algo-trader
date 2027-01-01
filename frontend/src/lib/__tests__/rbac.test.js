/**
 * rbac.test.js — frontend/backend RBAC drift guard.
 *
 * `frontend/src/lib/rbac.js`'s FALLBACK_CAPS is a cosmetic UI-gating mirror of
 * `backend/api/rbac.py::CAPS` (the backend enforces every capability
 * server-side). The expected roles are read from rbac.py itself (#41 CFG-34),
 * so there is no third hand-kept copy here.
 *
 * Exercises the real exported `hasCap()` (with caps=null, forcing the
 * FALLBACK_CAPS path) and `capsForRole()`.
 */
import { describe, it, expect } from 'vitest';
// @ts-ignore -- node:fs types are not installed for svelte-check; vitest resolves it at runtime.
import { readFileSync } from 'node:fs';
// @ts-ignore -- node:url types are not installed for svelte-check; vitest resolves it at runtime.
import { fileURLToPath } from 'node:url';
import { hasCap, capsForRole } from '$lib/rbac.js';

const RBAC_PY = fileURLToPath(new URL('../../../../backend/api/rbac.py', import.meta.url));

/** {cap: [roles]} parsed out of the CAPS literal, comments stripped. */
function backendCaps() {
  const src = readFileSync(RBAC_PY, 'utf8').replace(/#.*$/gm, '');
  const start = src.indexOf('CAPS: dict[str, frozenset[str]] = {');
  const block = src.slice(start, src.indexOf('\n}', start));
  const rows = [...block.matchAll(/"(\w+)":\s*frozenset\(\{([^}]*)\}\)/g)];
  return Object.fromEntries(rows.map(([, cap, roles]) =>
    [cap, [...roles.matchAll(/"(\w+)"/g)].map((m) => m[1])]));
}

const BACKEND = backendCaps();
const BACKEND_ROLE_LISTS = {
  run_simulator: BACKEND.run_simulator,
  run_replay: BACKEND.run_replay,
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

describe('the whole fallback matrix equals rbac.py::CAPS', () => {
  it('parses the backend matrix', () => {
    expect(Object.keys(BACKEND).length).toBeGreaterThanOrEqual(40);
    expect(BACKEND.place_order).toEqual(['designated', 'trader']);
  });

  it.each(ALL_ROLES)('%s holds the same capabilities on both sides', (role) => {
    const backend = Object.keys(BACKEND).filter((c) => BACKEND[c].includes(role)).sort();
    expect(capsForRole(role).sort()).toEqual(backend);
  });
});
