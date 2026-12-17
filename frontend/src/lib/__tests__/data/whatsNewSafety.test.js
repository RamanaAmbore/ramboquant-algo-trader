// Shape + evidence checks for the About page's "What's new" strip and
// "Built to be safe" card.
import { describe, it, expect } from 'vitest';
// @ts-ignore -- node:fs types are not installed for svelte-check; vitest resolves it at runtime.
import { existsSync } from 'node:fs';
// @ts-ignore -- node:url types are not installed for svelte-check; vitest resolves it at runtime.
import { fileURLToPath } from 'node:url';
import { WHATS_NEW } from '$lib/data/whatsNew.js';
import { SAFETY_RULES } from '$lib/data/safetyRules.js';

const repoRoot = fileURLToPath(new URL('../../../../../', import.meta.url));

describe('WHATS_NEW', () => {
  it('has 4-6 non-empty entries', () => {
    expect(WHATS_NEW.length).toBeGreaterThanOrEqual(4);
    expect(WHATS_NEW.length).toBeLessThanOrEqual(6);
    for (const e of WHATS_NEW) {
      expect(e.title.trim()).not.toBe('');
      expect(e.body.trim()).not.toBe('');
      expect(e.date).toMatch(/^2026-12-\d{2}$/);
      expect(e.ref).toMatch(/^[0-9a-f]{7,40}$/);
    }
  });
  it('is sorted newest first', () => {
    const dates = WHATS_NEW.map((e) => e.date);
    expect([...dates].sort().reverse()).toEqual(dates);
  });
  it('has unique commit refs', () => {
    expect(new Set(WHATS_NEW.map((e) => e.ref)).size).toBe(WHATS_NEW.length);
  });
});

describe('SAFETY_RULES', () => {
  it('lists the six required rules plus the MCP gate', () => {
    expect(SAFETY_RULES.map((r) => r.id)).toEqual([
      'closed-hours', 'masked-accounts', 'prod-live-or-halt', 'halt-read-fresh',
      'margin-advisory', 'stale-never-cached', 'mcp-gated',
    ]);
  });
  it('every rule has text and at least one pointer that exists on disk', () => {
    for (const r of SAFETY_RULES) {
      expect(r.title.trim()).not.toBe('');
      expect(r.rule.trim()).not.toBe('');
      expect(r.pointers.length).toBeGreaterThan(0);
      for (const p of r.pointers) {
        expect(existsSync(repoRoot + p.path), `${r.id}: ${p.path} must exist`).toBe(true);
        if (p.kind === 'test') expect(p.path).toMatch(/(^|\/)test_.*\.py$|\.test\.js$/);
      }
    }
  });
});
