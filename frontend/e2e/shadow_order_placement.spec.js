/**
 * Shadow mode — source-level guard for the navbar's API-unreachable fallback.
 *
 * SHADOW is reachable on dev only (Sprint 8). The stateful, LIVE dev-API tests
 * that flip the real execution mode (POST /api/admin/execution/mode) moved to
 * shadow_order_placement.live.spec.js (2026-12-21) — they are excluded from the
 * default run and from the affected/strict gate, and run via
 * `npm run test:e2e:live` against a real dev server.
 *
 * This file has NO backend dependency: it reads +layout.svelte source text and
 * asserts the dev fallback allowedModes list includes 'shadow', and that the
 * prod fallback is fail-closed to []. Safe on every project and in the gate.
 */

import { test, expect } from '@playwright/test';
import { readFileSync } from 'fs';

test.setTimeout(90_000);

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
