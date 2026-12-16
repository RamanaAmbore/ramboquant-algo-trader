// Agent editor — log tags. Updated 2026-12-16 after the automation Agents tab
// was rebuilt (commit 36552b2bd) and the in-row Structured-JSON editor, which
// held the Sprint 4 channel-tag chips and log-match builder, was deleted.
// Log matching now lives in the CLI grammar: `log(tag=..., min_level=..., where=...)`
// is a condition leaf written in AgentCliEditor's statement text.
//
// Source-level guard, no server or auth needed. Reads the real source files.
//
// Five quality dimensions:
//   1. SSOT    — the log(...) condition is parsed by the one CLI grammar in agents.js.
//   2. Perf    — pure fs read, no browser.
//   3. Stale   — guards that the retired in-row editor does not silently return.
//   4. Reuse   — the automation page drives the shared AgentCliEditor component.
//   5. UX      — the Edit path decompiles a row into editable CLI text.

import { test, expect } from '@playwright/test';
import { readFileSync } from 'fs';

const page$ = readFileSync(
  new URL('../src/routes/(algo)/automation/+page.svelte', import.meta.url).pathname, 'utf8'
);
const grammar = readFileSync(
  new URL('../src/lib/command/grammars/agents.js', import.meta.url).pathname, 'utf8'
);

test.describe('agent editor — log tags (CLI grammar)', () => {
  test('log(...) condition keeps its tag, min_level and where keys in the CLI grammar', () => {
    expect(grammar).toMatch(/log\(\.\.\.\)/);
    expect(grammar).toMatch(/\['tag', 'min_level', 'where'\]/);
  });

  test('the retired in-row log-tag chips and log-match builder do not return to the automation page', () => {
    expect(page$).not.toMatch(/toggleChannelTag/);
    expect(page$).not.toMatch(/addLogMatch/);
    expect(page$).not.toMatch(/log-match-add/);
  });

  test('the automation page drives the shared AgentCliEditor for create and edit', () => {
    expect(page$).toMatch(/AgentCliEditor/);
    expect(page$).toMatch(/decompileAgent/);
  });
});
