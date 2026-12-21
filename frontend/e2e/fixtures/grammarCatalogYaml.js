/**
 * Real Agent-grammar catalog for Console / Agents CLI specs, built from the
 * SAME YAML the backend seeds `grammar_tokens` from
 * (`backend/config/grammars/agent_grammar.yaml`, `system_tokens:`).
 *
 * Why read the YAML instead of hand-writing rows: the CLI editor's compile,
 * click-to-describe and kind-selector behaviour depend on the real
 * `description`, `params_schema` and `value_type` of dozens of tokens
 * (order, pnl, positions.total, telegram, render, ...). Hand-copied rows
 * drift and silently change what the spec is exercising. Parsing the YAML
 * keeps the mock payload byte-for-byte the shape `GET
 * /api/admin/grammar/tokens` returns for a seeded system token
 * (`GrammarTokenOut` in `backend/api/schemas.py`).
 *
 * `mockGrammarCatalog(page)` answers every GET on the catalog route with the
 * rows for the requested `grammar` query param. Non-GET requests fall
 * through untouched. Specs that need a spec-local row pass it as
 * `extraRows`.
 */

import { readFileSync } from 'node:fs';
import { fileURLToPath } from 'node:url';
import yaml from 'js-yaml';

const YAML_PATH = fileURLToPath(
  new URL('../../../backend/config/grammars/agent_grammar.yaml', import.meta.url),
);

/** Parsed once per worker process. */
let _systemRows = null;

/** Maps one YAML `system_tokens` entry to the `GrammarTokenOut` shape. */
function toGrammarTokenOut(t, idx) {
  return {
    id: idx + 1,
    grammar_kind: t.grammar_kind,
    token_kind: t.token_kind,
    token: t.token,
    value_type: t.value_type ?? null,
    units: t.units ?? null,
    description: t.description ?? '',
    resolver: t.resolver ?? null,
    params_schema: t.params_schema ?? null,
    enum_values: t.enum_values ?? null,
    template_body: t.template_body ?? null,
    is_system: true,
    is_active: true,
    mutually_exclusive_groups: null,
  };
}

/** @returns {any[]} every real system grammar token, as the API serves it. */
export function systemGrammarRows() {
  if (!_systemRows) {
    const doc = yaml.load(readFileSync(YAML_PATH, "utf8"));
    _systemRows = (doc.system_tokens || []).map(toGrammarTokenOut);
    // Mirrors backend/api/routes/grammar.py _render_action_catalog_rows(): the
    // kind=event render action's own params (render/gate/channel_key) are a
    // synthetic `render_action` row served only for grammar=action.
    const renderSchema = doc.event_actions?.render?.params_schema;
    if (renderSchema) {
      _systemRows.push({
        id: -3_000_000,
        grammar_kind: "action",
        token_kind: "render_action",
        token: "render",
        value_type: null,
        units: null,
        description: "kind='event' agent render-action optional params (e.g. gate).",
        resolver: null,
        params_schema: renderSchema,
        enum_values: null,
        template_body: null,
        is_system: true,
        is_active: true,
        mutually_exclusive_groups: null,
      });
    }
  }
  return _systemRows;
}

/**
 * @param {import('@playwright/test').Page} page
 * @param {any[]} [extraRows] spec-local rows appended to the real catalog
 */
export async function mockGrammarCatalog(page, extraRows = []) {
  const all = [...systemGrammarRows(), ...extraRows];
  await page.route((url) => new URL(url).pathname === '/api/admin/grammar/tokens', (route) => {
    if (route.request().method() !== 'GET') return route.fallback();
    const grammar = new URL(route.request().url()).searchParams.get('grammar');
    const rows = grammar ? all.filter((r) => r.grammar_kind === grammar) : all;
    return route.fulfill({ status: 200, contentType: 'application/json', body: JSON.stringify(rows) });
  });
}
