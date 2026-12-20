// safetyRules.js - the "Built to be safe" card on the algo About page.
// A rule is only listed with a pointer to the test (or, for `kind: 'code'`, the
// source file whose docstring states the invariant) that enforces it.
// safetyRules.test.js fails when a pointer path does not exist, so a claim can
// not outlive its evidence. Paths are repo-root relative.

/** @type {Array<{id: string, title: string, rule: string, pointers: Array<{path: string, kind: 'test'|'code'}>}>} */
export const SAFETY_RULES = [
  {
    id: 'closed-hours',
    title: 'No broker calls while markets are closed',
    rule: 'When every segment is closed, routes serve the last in-session snapshot with its captured-at stamp and make no broker call.',
    pointers: [
      { path: 'backend/tests/test_closed_window_broker_gating.py', kind: 'test' },
      { path: 'backend/tests/test_closed_hours_snapshot_routes.py', kind: 'test' },
    ],
  },
  {
    id: 'masked-accounts',
    title: 'Accounts are masked',
    rule: 'Broker account identifiers are masked in logs, alerts and shared pages; the raw id is shown only to admin views.',
    pointers: [
      { path: 'backend/tests/test_accounts_mask.py', kind: 'test' },
      { path: 'backend/tests/test_mask_account_in_text.py', kind: 'test' },
    ],
  },
  {
    id: 'prod-live-or-halt',
    title: 'Production is LIVE or HALT only',
    rule: 'Production resolves every fire to live or halt; paper, shadow, sim and replay cannot run there.',
    pointers: [{ path: 'backend/tests/test_prod_live_only.py', kind: 'test' }],
  },
  {
    id: 'halt-read-fresh',
    title: 'HALT is read fresh',
    rule: 'The kill switch is re-read at every path that can place or resume a broker order, including each row of a multi-row fan-out, so flipping it mid-run stops the rest.',
    pointers: [
      { path: 'backend/tests/test_audit2_g4_halt_fanout_staleness.py', kind: 'test' },
      { path: 'backend/tests/test_f1_halt_blocks_release_and_chase_recovery.py', kind: 'test' },
    ],
  },
  {
    id: 'margin-advisory',
    title: 'A margin estimate is advisory',
    rule: 'A margin estimate never blocks placement by default; the broker\'s own order call is the authority. A setting restores the hard gate.',
    pointers: [{ path: 'backend/tests/test_preflight_margin_never_blocks_2026_12_16.py', kind: 'test' }],
  },
  {
    id: 'stale-never-cached',
    title: 'Stale or fallback data is flagged, never cached',
    rule: 'A response served from a snapshot fallback or a stale live read is marked degraded and is never written to the persistent cache, so a reload cannot show it as fresh.',
    pointers: [
      { path: 'frontend/src/lib/__tests__/data/dataStore.test.js', kind: 'test' },
      { path: 'backend/tests/test_positions_degradation_integration.py', kind: 'test' },
    ],
  },
  {
    id: 'mcp-gated',
    title: 'Chat can propose, not execute',
    rule: 'MCP writes that place or change orders and agents need a per-call operator-minted confirm token, and chat-created agent drafts always land inactive.',
    pointers: [{ path: 'backend/mcp/kite_server.py', kind: 'code' }],
  },
];
