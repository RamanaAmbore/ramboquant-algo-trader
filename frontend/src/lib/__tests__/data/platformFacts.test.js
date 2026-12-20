// The algo About page (/showcase) must take its counts from the generated
// platformFacts.json (scripts/generate_platform_facts.py; pytest
// test_platform_facts_drift.py keeps the JSON in sync with the code), never
// from hand-typed literals.
import { describe, it, expect } from 'vitest';
// @ts-ignore -- node:fs types are not installed for svelte-check; vitest resolves it at runtime.
import { readFileSync } from 'node:fs';
// @ts-ignore -- node:url types are not installed for svelte-check; vitest resolves it at runtime.
import { fileURLToPath } from 'node:url';
import facts from '$lib/generated/platformFacts.json';

const page = readFileSync(
  fileURLToPath(new URL('../../../routes/(algo)/showcase/+page.svelte', import.meta.url)), 'utf8');

describe('platformFacts.json', () => {
  it('has the shape the page reads', () => {
    expect(facts.mcpTools.read + facts.mcpTools.persist + facts.mcpTools.gated).toBe(facts.mcpTools.total);
    expect(facts.brokerAdapters.count).toBe(facts.brokerAdapters.classes.length);
    expect(facts.executionModes.count).toBe(facts.executionModes.modes.length);
    expect(facts.executionModes.modes).not.toContain('halt');
    expect(facts.chartLibraries.count).toBe(0);
  });
});

describe('/showcase uses the generated facts', () => {
  it('imports the JSON and derives each registry-backed fact from it', () => {
    expect(page).toContain("from '$lib/generated/platformFacts.json'");
    for (const key of ['brokerAdapters.count', 'executionModes.count', 'mcp.total', 'chartLibraries.count']) {
      expect(page).toContain(key);
    }
  });
  it('has no hand-typed registry counts left', () => {
    expect(page).not.toMatch(/val: '(3|5|26|34|0)'/);
    expect(page).not.toMatch(/\b(26|18) (MCP tools|read)\b/);
    expect(page).toContain('${mcp.read} read');
  });
});
