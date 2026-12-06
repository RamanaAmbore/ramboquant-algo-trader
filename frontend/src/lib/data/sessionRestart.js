// sessionRestart.js — pure mapping from a live sim/replay status
// snapshot (GET /api/simulator/status, GET /api/replay/status) to the
// payload needed to Restart that SAME run: close, then start again
// with the SAME parameters, never silently different.
//
// Used by SessionOwnershipBanner.svelte's Restart action (Sprint 15,
// navbar ownership banner). Kept pure + separately tested (see
// frontend/src/lib/__tests__/data/sessionRestart.test.js) because the
// "same params" claim is the one thing Restart must never get wrong —
// a Playwright assertion that "the /start body equals the /status body"
// would NOT literally hold (see the spread_pct note below), so this
// module's own unit tests are the real correctness proof.
//
// KNOWN GAPS (flagged, not fixed — the status snapshot genuinely does
// not carry these fields, so Restart cannot reproduce them without a
// backend change to persist the original start request):
//   sim:    pct_overrides, walk_drift/walk_vol/walk_seed,
//           chase_max_attempts, custom_positions, record_mode/
//           recording_label are all dropped on Restart. `only_agent_ids`
//           and `positions_every_n_ticks`/`market_state_preset` ARE
//           carried forward (present on the snapshot).
//   replay: spread_pct is not in ReplayDriver.snapshot() at all, so a
//           Restart always falls back to the backend's own default
//           (0.10) regardless of what the original run used. `symbols`
//           reflects resolved candle keys, so a symbol whose historical
//           fetch failed on the original run silently drops out of the
//           Restart too.

/**
 * Map a GET /api/simulator/status snapshot to a /api/simulator/start
 * payload that reproduces the SAME run.
 *
 * @param {any} snap
 * @returns {{ok: true, scenario: string, rate_ms: number, opts: Record<string, any>} | {ok: false, reason: string}}
 */
export function simRestartPayload(snap) {
  if (!snap || !snap.scenario) {
    return {
      ok: false,
      reason: 'No scenario recorded for this run — cannot restart with matching parameters.',
    };
  }
  if (snap.run_active) {
    // Multi-iteration (start-run) mode has its own stop/resume
    // semantics the plain /start endpoint can't reproduce — restarting
    // a multi-iteration run through /start would silently drop
    // iteration mode, which this feature's own contract forbids
    // ("never silently changes them"). Refuse rather than guess.
    return {
      ok: false,
      reason: 'Multi-iteration run — restart it from the Sandbox page, not this banner.',
    };
  }
  return {
    ok: true,
    scenario: snap.scenario,
    rate_ms: snap.rate_ms ?? 2000,
    opts: {
      seed_mode: snap.seed_mode || 'scripted',
      only_agent_ids: (Array.isArray(snap.only_agent_ids) && snap.only_agent_ids.length)
        ? snap.only_agent_ids
        : null,
      positions_every_n_ticks: snap.positions_every_n_ticks ?? null,
      market_state_preset: snap.market_state_preset || null,
      // The /start route divides the UI-facing percent value by 100
      // before storing it internally as a fraction, and the snapshot
      // returns that stored FRACTION verbatim (e.g. 0.001, not 0.10).
      // Restoring it through the same /start payload shape needs the
      // inverse ×100, or the spread silently shrinks 100× on Restart.
      spread_pct: snap.spread_pct != null ? Number(snap.spread_pct) * 100 : null,
    },
  };
}

/**
 * Map a GET /api/replay/status snapshot to a /api/replay/start payload
 * that reproduces the SAME run.
 *
 * @param {any} snap
 * @returns {{ok: true, payload: Record<string, any>} | {ok: false, reason: string}}
 */
export function replayRestartPayload(snap) {
  if (!snap || !snap.date_from || !snap.date_to) {
    return {
      ok: false,
      reason: 'No date range recorded for this run — cannot restart with matching parameters.',
    };
  }
  return {
    ok: true,
    payload: {
      symbols: Array.isArray(snap.symbols) ? snap.symbols : [],
      date_from: snap.date_from,
      date_to: snap.date_to,
      interval: snap.interval || '5minute',
      rate_ms: snap.rate_ms ?? 100,
      agent_ids: (Array.isArray(snap.agent_ids) && snap.agent_ids.length)
        ? snap.agent_ids
        : undefined,
    },
  };
}
