/**
 * `#priority` meta tag (#197): compile, decompile and Console dispatch.
 * See docs/features/agent-priority.md.
 */
import { describe, it, expect, vi, beforeEach } from 'vitest';
// @ts-ignore -- node types are not installed for svelte-check; vitest resolves them at runtime.
import { readFileSync } from 'node:fs';
// @ts-ignore -- node types are not installed for svelte-check; vitest resolves them at runtime.
import { fileURLToPath } from 'node:url';
import yaml from 'js-yaml';

const createAgent = vi.fn();
const updateAgent = vi.fn();
vi.mock('$lib/data/instruments', () => ({ getInstrument: vi.fn(() => null), listExchangesForSymbol: vi.fn(() => []) }));
vi.mock('$lib/api', () => ({
  fetchGrammarTokens: vi.fn(),
  createAgent: (...a) => createAgent(...a),
  updateAgent: (...a) => updateAgent(...a),
}));

const { buildCatalog, compileAgentCliStatement, decompileAgent, decompileMetaClause } =
  await import('$lib/command/grammars/agents.js');
const { submitConsoleAgent, updateConsoleAgent } = await import('$lib/command/consoleDispatch.js');

// The same YAML the backend seeds the token catalog from.
const YAML_PATH = fileURLToPath(new URL('../../../../backend/config/grammars/agent_grammar.yaml', import.meta.url));
const CATALOG = buildCatalog(/** @type {any} */ (yaml.load(readFileSync(YAML_PATH, 'utf8'))).system_tokens);
const BASE = 'WHEN pnl@positions.total < -50000 DO alert(telegram) #name=stop-loss';
const compile = (text) => compileAgentCliStatement(text, CATALOG, {});
const errorsOf = (text) => {
  const r = compile(text);
  expect(r.ok).toBe(false);
  return r.errors.map((e) => e.message).join(' | ');
};

beforeEach(() => { createAgent.mockReset(); updateAgent.mockReset(); });

describe('compile #priority', () => {
  it('without the tag, output carries no run_priority and equals the tagged output apart from it', () => {
    const plain = compile(BASE);
    expect(plain.ok).toBe(true);
    expect('run_priority' in plain.agent).toBe(false);
    const { run_priority, ...rest } = compile(`${BASE} #priority=1`).agent;
    expect(run_priority).toBe(1);
    expect(rest).toEqual(plain.agent);
  });

  it.each([1, 5, 9])('accepts %i as an integer', (n) => {
    expect(compile(`${BASE} #priority=${n}`).agent.run_priority).toBe(n);
  });

  it.each(['0', '10', 'high', '01', '1.5'])('rejects %s', (v) => {
    expect(errorsOf(`${BASE} #priority=${v}`)).toContain('#priority must be a whole number 1 to 9');
  });

  it('rejects two values and a duplicate tag', () => {
    expect(errorsOf(`${BASE} #priority=1,2`)).toContain('takes exactly one value');
    expect(errorsOf(`${BASE} #priority=1 #priority=2`)).toContain("duplicate meta tag '#priority'");
  });

  it('lists #priority in the unknown-tag message', () => {
    expect(errorsOf(`${BASE} #prio=1`)).toContain('#name, #desc, #tag, #group, #priority');
  });

  it('is rejected on a token', () => {
    expect(errorsOf('token(kind=condition) pnl@positions.total < -1 #name=t1 #priority=1'))
      .toContain('#priority is only for agents');
  });

  it('is rejected on a bare order', () => {
    expect(errorsOf('order(account="AB1234", symbol="NIFTY25JULFUT", side="BUY", lots=1) #priority=1'))
      .toContain('meta tags only apply to agents');
  });
});

describe('decompile #priority', () => {
  const decompile = (extra) => {
    const a = compile(BASE).agent;
    return decompileAgent({ ...a, name: 'stop-loss', ...extra }, CATALOG);
  };

  it('writes the tag back and recompiles to the same value', () => {
    const dec = decompile({ run_priority: 1 });
    expect(dec.text).toContain('#priority=1');
    expect(compile(dec.text).agent.run_priority).toBe(1);
  });

  it.each([5, undefined, null])('omits the tag for %s, leaving the text unchanged', (v) => {
    expect(decompile({ run_priority: v }).text).toBe(decompile({}).text);
    expect(decompile({ run_priority: v }).text).not.toContain('#priority');
  });

  it('ignores the severity-word priority field of an API row', () => {
    expect(decompileMetaClause({ name: 'x', priority: 'high', run_priority: 5 }).text).toBe('#name=x');
  });
});

describe('Console dispatch run_priority', () => {
  it.each([[BASE, 5], [`${BASE} #priority=2`, 2]])('create sends a number for %s', async (text, n) => {
    await submitConsoleAgent(compile(text).agent, text);
    expect(createAgent.mock.calls[0][0].run_priority).toBe(n);
  });

  it.each([[BASE, 5], [`${BASE} #priority=2`, 2]])('update sends a number for %s', async (text, n) => {
    await updateConsoleAgent('stop-loss', compile(text).agent, text);
    expect(updateAgent.mock.calls[0][1].run_priority).toBe(n);
  });
});
