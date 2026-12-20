/**
 * Deterministic Agent-grammar catalog for Console CLI specs.
 *
 * The Console CLI compiles against the `/api/admin/grammar/tokens?grammar=…`
 * catalog. Specs that exercise compile + submit must not depend on whatever
 * the shared dev backend's grammar_tokens table currently holds (dev lags
 * workshop, so Wave-2 rows are sometimes absent). This fixture carries the
 * minimal real rows the statements under test need — mirrored from the
 * fixture catalog in `src/lib/__tests__/agentsGrammar.test.js` (same
 * params_schema shapes as `backend/config/grammars/agent_grammar.yaml`).
 *
 * `mockConsoleCliCatalog(page)` answers every GET on the catalog route with
 * the rows for the requested `grammar` query param. Non-GET requests fall
 * through untouched.
 */

/** Catalog description for the `pnl` metric (asserted verbatim by the hover-description spec). */
export const PNL_DESCRIPTION = 'Realised plus unrealised P&L of the matched scope, in account currency.';

export const ROWS = [
  { grammar_kind: 'condition', token_kind: 'metric', token: 'pnl', value_type: 'number', params_schema: null, description: PNL_DESCRIPTION },
  { grammar_kind: 'condition', token_kind: 'scope', token: 'positions.total', params_schema: null },
  { grammar_kind: 'notify', token_kind: 'channel', token: 'telegram', value_type: 'enum', params_schema: { gate: { type: 'boolean', required: false } } },
  { grammar_kind: 'notify', token_kind: 'channel', token: 'log', value_type: 'enum', params_schema: null },
  {
    grammar_kind: 'action', token_kind: 'render_action', token: 'render', value_type: 'void',
    params_schema: { render: { type: 'freetext', required: true }, gate: { type: 'boolean', required: false } },
  },
  {
    grammar_kind: 'condition', token_kind: 'log_filter', token: 'log', value_type: 'void',
    params_schema: {
      tag: { type: 'freetext', required: true },
      min_level: { type: 'enum', enum: ['DEBUG', 'INFO', 'WARNING', 'ERROR', 'CRITICAL'], default: 'INFO' },
      where: { type: 'object', required: false },
    },
  },
];

/**
 * @param {import('@playwright/test').Page} page
 * @param {any[]} [extraRows] extra catalog rows appended to ROWS (spec-local tokens)
 */
export async function mockConsoleCliCatalog(page, extraRows = []) {
  const all = [...ROWS, ...extraRows];
  await page.route((url) => new URL(url).pathname === '/api/admin/grammar/tokens', (route) => {
    if (route.request().method() !== 'GET') return route.fallback();
    const grammar = new URL(route.request().url()).searchParams.get('grammar');
    const rows = grammar ? all.filter((r) => r.grammar_kind === grammar) : all;
    return route.fulfill({ status: 200, contentType: 'application/json', body: JSON.stringify(rows) });
  });
}
