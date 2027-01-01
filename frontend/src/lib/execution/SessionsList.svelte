<!--
  SessionsList — history of every past AND current paper / shadow / sim /
  replay session (Sprint 22a). Generalizes RecordingsPanel.svelte's
  sim-only "Replays tab" convention (same table/row/empty-state shape,
  `fmtTsIST` date formatting) to cover every non-live execution mode,
  not just recorded sim runs.

  Sprint 22b — the "Replay this session" action is wired: enabled for a
  past (ended_at != null), closed sim/replay row whose `has_start_params`
  is true. Paper/shadow rows and a still-RUNNING row stay disabled
  (nothing stored to replay / would just 409 "already running") — same
  "disable where the server would reject it anyway" convention as the
  CHASE/DRAFT/HEDGE disable pattern elsewhere in this app.

  Read-only list: fetches GET /api/admin/execution/sessions via
  `fetchModeSessions()` (api.js) and renders. Polled on a slow cadence
  via `visibleInterval` so a background tab doesn't burn requests. The
  Replay action itself is a one-off POST via `replayModeSession()`.
-->
<script>
  import { onMount, onDestroy } from 'svelte';
  import CardHeader from '$lib/CardHeader.svelte';
  import EmptyState from '$lib/EmptyState.svelte';
  import LoadingSkeleton from '$lib/LoadingSkeleton.svelte';
  import EquityCurve from '$lib/EquityCurve.svelte';
  import { visibleInterval, POLL_MEDIUM_MS } from '$lib/stores';
  import { fmtTsIST } from '$lib/dateFormat.js';
  import { fetchModeSessions, replayModeSession } from '$lib/api';
  import { toast } from '$lib/data/toastStore.svelte.js';
  import { moneyFmt } from '$lib/data/moneyFmt';

  // `null` = never loaded yet (distinct from "loaded, zero rows") so a
  // failed/404 first fetch never renders as a confirmed-empty list —
  // same "fetch failed vs succeeded with nothing" distinction
  // module-level caches in this codebase (e.g. templates.js) already
  // enforce. A FAILED poll also leaves the previous good list in place
  // rather than clearing it.
  let sessions = $state(/** @type {any[] | null} */ (null));
  let loading = $state(false);
  let error = $state('');

  /** @type {(() => void) | null} */
  let _pollStop = null;

  async function _load() {
    loading = true;
    try {
      const resp = await fetchModeSessions({ limit: 50 });
      sessions = Array.isArray(resp?.sessions) ? resp.sessions : [];
      error = '';
    } catch (e) {
      error = e?.message || 'failed to load sessions';
      // Deliberately do NOT clear `sessions` here — a transient poll
      // failure must not blank an already-rendered good list, and must
      // not be mistaken for a confirmed-empty one either.
    } finally {
      loading = false;
    }
  }

  onMount(() => {
    _load();
    // 15s cadence, paused in a hidden/background tab — the list only
    // changes on a Start/Stop elsewhere, so there's no need for the
    // sub-5s cadence RecordingsPanel uses while actively replaying.
    _pollStop = visibleInterval(() => { _load(); }, POLL_MEDIUM_MS);
  });

  onDestroy(() => {
    _pollStop?.();
  });

  /** Mirrors RecordingsPanel's own `_fmtDate` — IST-pinned, matches the
   *  existing precedent surface's display shape exactly. */
  function _fmtDate(iso) {
    return fmtTsIST(iso, 'shortDateTime');
  }

  /** @param {string|null} startedAt @param {string|null} endedAt */
  function _fmtDuration(startedAt, endedAt) {
    if (!startedAt) return '—';
    const start = new Date(startedAt).getTime();
    if (Number.isNaN(start)) return '—';
    const end = endedAt ? new Date(endedAt).getTime() : Date.now();
    if (Number.isNaN(end)) return '—';
    const sec = Math.max(0, (end - start) / 1000);
    if (sec < 60) return `${Math.round(sec)}s`;
    const totalMin = Math.floor(sec / 60);
    if (totalMin < 60) return `${totalMin}m ${Math.round(sec % 60)}s`;
    const hrs = Math.floor(totalMin / 60);
    const mins = totalMin % 60;
    return `${hrs}h ${mins}m`;
  }

  /** Mode pill CSS class — reuses the app.css SSOT (`.mode-pill-*`,
   *  canonical home: navbar MODE_COLOR comment in (algo)/+layout.svelte)
   *  rather than inventing a new color mapping. `sim`/`replay` both
   *  resolve to the green pill already defined there. */
  function _modeClass(mode) {
    const m = String(mode || '').toLowerCase();
    if (['sim', 'replay', 'paper', 'shadow'].includes(m)) return `mode-pill-${m}`;
    return 'mode-pill-unknown';
  }

  // ── Sprint 22b — "Replay this session" ──────────────────────────────

  /** A row can be replayed only if the server would actually accept it:
   *  sim/replay mode, closed (ended_at != null — a still-RUNNING row
   *  would just 400 "already running"), and `has_start_params` true
   *  (a pre-Sprint-22b row, or one whose params failed to serialize,
   *  has nothing stored to replay). */
  function _canReplay(s) {
    return ['sim', 'replay'].includes(String(s.mode || '').toLowerCase())
      && s.ended_at != null
      && !!s.has_start_params;
  }

  /** @param {any} s */
  function _replayTooltip(s) {
    if (!['sim', 'replay'].includes(String(s.mode || '').toLowerCase())) {
      return 'Paper/shadow sessions have no stored scenario or date range to replay.';
    }
    if (s.ended_at == null) {
      return 'Still running — stop it first, or replay it once it ends.';
    }
    if (!s.has_start_params) {
      return 'No stored start params for this session (predates replay-from-session).';
    }
    return 'Re-run this session with a fresh start, under your own identity.';
  }

  /** @type {number | null} */
  let _replayingId = $state(null);
  // Component-level conflict state — mirrors SimulatorPanel.svelte's own
  // `_modeConflict` convention (409 surfaced with a one-click admin
  // takeover retry), scoped here to the one row that triggered it.
  let _modeConflict = $state(/** @type {{ sessionId: number, message: string } | null} */ (null));

  /** @param {any} s @param {boolean} [force] */
  async function _doReplay(s, force = false) {
    _replayingId = s.id;
    _modeConflict = null;
    try {
      await replayModeSession(s.id, { force });
      toast.success(`Replaying session #${s.id} (${String(s.mode || '').toUpperCase()})`);
      _load();
    } catch (e) {
      if (e?.status === 409) {
        _modeConflict = {
          sessionId: s.id,
          message: e.fullMessage || e.detail || e.message || 'Session already active.',
        };
      } else {
        toast.error(e?.fullMessage || e?.detail || e?.message || 'Replay failed.');
      }
    } finally {
      _replayingId = null;
    }
  }

  // ── Sprint 29 — completed-session equity curve + stats detail ───────

  // Single accordion slot (never a Set of ids): EquityCurve.svelte's
  // SVG hardcodes `id="eq-grad-up"` on its own gradient def, which only
  // ever behaves correctly today because it has exactly one existing
  // caller in the DOM at a time (SimulatorPanel.svelte, mutually
  // exclusive with this tab in the parent +page.svelte's own
  // {#if}/{:else if} tab switch). Two EquityCurve instances expanded
  // simultaneously here would share that one id and could render with
  // the wrong instance's gradient split. One-row-open-at-a-time avoids
  // that entirely, without needing to touch EquityCurve's own markup.
  let expandedId = $state(/** @type {number | null} */ (null));

  /** A row has nothing to expand into when the backend never computed
   *  (or never persisted) a summary for it — a still-running session, a
   *  paper/shadow session, or a pre-Sprint-27 row. `== null` on purpose
   *  (not `!s.summary`) so a confirmed-empty `{}` summary — which can't
   *  happen today but costs nothing to guard — wouldn't be mistaken for
   *  "no summary at all". */
  function _hasSummary(s) {
    return s.summary != null;
  }

  /** @param {number} id */
  function _toggleExpand(id) {
    expandedId = expandedId === id ? null : id;
  }

  /** Routed through moneyFmt so the navbar currency selector applies
   *  (symbol-prefixed, minus before the symbol, no "+"; colour carries direction). */
  function _fmtMoney(v) {
    return moneyFmt(Number(v) || 0);
  }

  /** `max_drawdown` (`mode_session_summary.py:_compute_max_drawdown()`)
   *  is always a non-negative peak-to-trough MAGNITUDE, never a signed
   *  P&L value — negated before formatting so it reads as the decline
   *  it represents, distinct from the signed Net P&L stat beside it. */
  function _fmtDrawdown(v) {
    const n = Number(v) || 0;
    return n > 0 ? _fmtMoney(-n) : _fmtMoney(0);
  }
</script>

<section class="sl-card">
  <CardHeader title="Sessions" showControls={false} detectOverflow={false}>
    {#snippet left()}
      <span class="sl-count" title={`${sessions?.length ?? 0} shown`}>{sessions?.length ?? 0}</span>
    {/snippet}
    {#snippet right()}
      <button type="button" class="sl-refresh" onclick={_load}
              disabled={loading}>{loading ? '…' : '↻'}</button>
    {/snippet}
  </CardHeader>

  {#if error}
    <div class="sl-err">⚠ {error}</div>
  {/if}

  {#if sessions === null}
    <!-- First load (or every load failed so far) — distinct from a
         confirmed-empty list below. Never shows the empty-state copy
         on a 404/network failure. -->
    <LoadingSkeleton variant="card" rows={4} />
  {:else if sessions.length === 0}
    <EmptyState
      title="No sessions yet"
      hint="A row lands here whenever a sim, backtest, paper or shadow session starts — current and past."
      icon="inbox"
    />
  {:else}
    <div class="sl-table" data-colw="sessions">
      <div class="sl-row sl-row-head">
        <span data-col="toggle" class="sl-col-toggle"></span>
        <span data-col="mode" class="sl-col-mode">Mode</span>
        <span data-col="owner" class="sl-col-owner">Owner</span>
        <span data-col="started" class="sl-col-started">Started</span>
        <span data-col="ended" class="sl-col-ended">Ended</span>
        <span data-col="duration" class="sl-col-duration">Duration</span>
        <span data-col="orders" class="sl-col-orders">Orders</span>
        <span data-col="events" class="sl-col-events">Events</span>
        <span data-col="action" class="sl-col-action"></span>
      </div>
      {#each sessions as s (s.id)}
        {@const isActive = s.ended_at == null}
        <div class="sl-row" class:sl-row-active={isActive}>
          <span class="sl-col-toggle">
            <!-- Sprint 29 — equity curve + stats detail for a completed
                 run. No affordance at all when the backend never
                 computed/persisted a summary (still running, paper/
                 shadow, or a pre-Sprint-27 row) — never a clickable
                 control that would open onto a broken/empty chart. -->
            {#if _hasSummary(s)}
              <button type="button" class="sl-expand-btn"
                      aria-expanded={expandedId === s.id}
                      aria-label={expandedId === s.id
                        ? `Collapse detail for session #${s.id}`
                        : `Expand detail for session #${s.id}`}
                      onclick={() => _toggleExpand(s.id)}>
                <span class="sl-expand-chevron"
                      class:sl-expand-chevron-open={expandedId === s.id}
                      aria-hidden="true">▸</span>
              </button>
            {:else}
              <span class="sl-expand-none" aria-hidden="true"
                    title="No summary recorded for this session">·</span>
            {/if}
          </span>
          <span class="sl-col-mode">
            <span class="mode-pill {_modeClass(s.mode)}">{String(s.mode || '?').toUpperCase()}</span>
          </span>
          <span class="sl-col-owner">{s.owner || '—'}</span>
          <span class="sl-col-started">{_fmtDate(s.started_at)}</span>
          <span class="sl-col-ended">
            {#if isActive}
              <!-- "RUNNING", never "LIVE" — LIVE already means real-money
                   mode elsewhere in this app (red .mode-pill-live); a
                   green "LIVE" badge next to a SIM pill on a non-live
                   session page would misread as that. -->
              <span class="sl-live"><span class="sl-live-dot" aria-hidden="true"></span>RUNNING</span>
            {:else}
              {_fmtDate(s.ended_at)}
            {/if}
          </span>
          <span class="sl-col-duration">{_fmtDuration(s.started_at, s.ended_at)}</span>
          <span class="sl-col-orders">{s.order_count ?? 0}</span>
          <span class="sl-col-events">{s.event_count ?? 0}</span>
          <span class="sl-col-action">
            <!-- Sprint 22b — "Replay this session". Disabled (greyed,
                 with a reason tooltip) whenever the server would reject
                 it anyway: paper/shadow, still-running, or no stored
                 start_params. -->
            <button type="button" class="sl-replay-btn"
                    disabled={!_canReplay(s) || _replayingId === s.id}
                    title={_replayTooltip(s)}
                    onclick={() => _doReplay(s)}>
              {_replayingId === s.id ? '…' : 'Replay'}
            </button>
          </span>
        </div>
        {#if s.end_reason}
          <div class="sl-reason">{s.end_reason}</div>
        {/if}
        {#if _modeConflict && _modeConflict.sessionId === s.id}
          <div class="sl-conflict">
            <span><b>Session conflict</b> — {_modeConflict.message}</span>
            <button type="button" class="sl-conflict-retry"
                    onclick={() => _doReplay(s, true)}>
              Force takeover &amp; retry
            </button>
          </div>
        {/if}
        {#if expandedId === s.id && _hasSummary(s)}
          <!-- Sprint 29 — win/loss/drawdown/fees stats + the completed
               run's equity curve. EquityCurve itself renders its own
               "No tick data recorded for this session." empty state
               when `equity_curve` is `[]` — never a blank/broken SVG.
               Sprint 30 — `benchmarkPoints` overlays the buy-and-hold
               comparison when `benchmark_curve` is non-empty; `?? []`
               (never `?? null`) matches `equity_curve`'s own
               always-an-array contract, so EquityCurve's `points != null
               && benchmarkPoints.length > 0` gate is the only thing
               deciding whether the second line actually draws. -->
          <div class="sl-detail">
            <div class="sl-detail-stats">
              <div class="sl-stat">
                <span class="sl-stat-label">Net P&amp;L</span>
                <span class="sl-stat-value"
                      class:sl-stat-up={(s.summary.net_pnl_remaining ?? 0) > 0}
                      class:sl-stat-down={(s.summary.net_pnl_remaining ?? 0) < 0}>
                  {_fmtMoney(s.summary.net_pnl_remaining)}
                </span>
              </div>
              <div class="sl-stat">
                <span class="sl-stat-label">Win / Loss / Scratch</span>
                <span class="sl-stat-value">
                  {s.summary.win_count ?? 0} / {s.summary.loss_count ?? 0} / {s.summary.scratch_count ?? 0}
                </span>
              </div>
              <div class="sl-stat">
                <span class="sl-stat-label">Max Drawdown</span>
                <span class="sl-stat-value">{_fmtDrawdown(s.summary.max_drawdown)}</span>
              </div>
              <div class="sl-stat">
                <span class="sl-stat-label">Fees</span>
                <span class="sl-stat-value">{_fmtMoney(s.summary.total_fees)}</span>
              </div>
              {#if (s.summary.hung_positions ?? 0) > 0}
                <div class="sl-stat">
                  <span class="sl-stat-label">Hung positions</span>
                  <span class="sl-stat-value">{s.summary.hung_positions}</span>
                </div>
              {/if}
            </div>
            <EquityCurve points={s.summary.equity_curve ?? []}
                         benchmarkPoints={s.summary.benchmark_curve ?? []}
                         height={150} title="" />
          </div>
        {/if}
      {/each}
    </div>
  {/if}
</section>

<style>
  .sl-card {
    background: linear-gradient(180deg, rgba(20,30,55,0.55) 0%, rgba(12,18,38,0.55) 100%);
    border: 1px solid color-mix(in srgb, var(--text-med) 12%, transparent);
    border-radius: 6px;
    padding: 0.7rem 0.85rem;
    margin: 0.7rem 0;
    display: flex;
    flex-direction: column;
    gap: 0.55rem;
  }
  .sl-count {
    font-size: var(--fs-sm);
    color: color-mix(in srgb, var(--text-med) 65%, transparent);
    font-family: var(--font-numeric);
  }
  .sl-refresh {
    margin-left: auto;
    background: var(--slate-10);
    border: 1px solid color-mix(in srgb, var(--text-med) 25%, transparent);
    color: color-mix(in srgb, var(--algo-slate) 85%, transparent);
    border-radius: 4px;
    padding: 0.18rem 0.5rem;
    font-size: var(--fs-lg);
    cursor: pointer;
  }
  .sl-refresh:hover { background: var(--white-08); }
  .sl-refresh:disabled { opacity: 0.45; cursor: not-allowed; }

  .sl-err {
    font-size: var(--fs-sm);
    color: var(--algo-red-text-bright);
    padding: 0.3rem 0.5rem;
    background: var(--c-short-10);
    border: 1px solid var(--algo-red-border-soft);
    border-radius: 3px;
  }

  .sl-table {
    display: flex;
    flex-direction: column;
    gap: 0.2rem;
    max-height: 26rem;
    overflow-y: auto;
    /* Unconditional (not only inside the mobile media query) — .sl-row's
       min-width:max-content means ANY container narrower than the row's
       own content needs horizontal scroll, not just the <640px case. */
    overflow-x: auto;
  }
  .sl-row {
    display: grid;
    grid-template-columns: var(--cw-toggle, 1.4rem) var(--cw-mode, 5.2rem) var(--cw-owner, 6rem) var(--cw-started, 8.5rem) var(--cw-ended, 8.5rem) var(--cw-duration, 5rem) var(--cw-orders, 4rem) var(--cw-events, 4rem) var(--cw-action, 4.2rem);
    /* Tracks sum to ~42rem, wider than the mobile breakpoint below.
       Without this, the row (a stretched flex item) clips its own
       border/background at container width while content spills into
       the scroll area — min-width:max-content keeps the row's own box
       (including the active-row tint) sized to its real content, so
       .sl-table's horizontal scroll carries the whole row, not just
       the overflowing text. */
    min-width: max-content;
    align-items: center;
    gap: 0.4rem;
    padding: 0.35rem 0.5rem;
    border: 1px solid color-mix(in srgb, var(--text-med) 12%, transparent);
    border-radius: 4px;
    background: var(--white-03);
    font-family: var(--font-numeric);
    font-size: var(--fs-sm);
    color: color-mix(in srgb, var(--algo-slate) 85%, transparent);
  }
  .sl-row-head {
    background: transparent;
    border: none;
    padding: 0 0.5rem;
    color: color-mix(in srgb, var(--text-med) 55%, transparent);
    font-size: var(--fs-xs);
    letter-spacing: 0.04em;
    text-transform: uppercase;
    font-weight: 600;
  }
  .sl-row-active {
    border-color: rgba(74,222,128,0.40);
    background: var(--algo-green-bg-soft);
  }
  .sl-col-mode { overflow: hidden; }
  .sl-col-owner, .sl-col-started, .sl-col-ended {
    overflow: hidden;
    text-overflow: ellipsis;
    white-space: nowrap;
  }
  .sl-col-orders, .sl-col-events, .sl-col-duration {
    text-align: right;
    font-variant-numeric: tabular-nums;
  }
  .sl-col-action { text-align: right; }

  /* "RUNNING" indicator — visually distinguishes a currently-active
     session (ended_at === null) from a historical row, same dot-pulse
     convention SessionOwnershipBanner.svelte's `.sob-dot` already
     established. Deliberately not "LIVE" (see markup comment above). */
  .sl-live {
    display: inline-flex;
    align-items: center;
    gap: 0.3rem;
    color: var(--c-long);
    font-weight: 700;
    letter-spacing: 0.04em;
  }
  .sl-live-dot {
    width: 0.4rem;
    height: 0.4rem;
    border-radius: 50%;
    background: var(--c-long);
    box-shadow: 0 0 0 2px var(--algo-green-18);
    animation: sl-pulse 1.6s ease-in-out infinite;
  }
  @keyframes sl-pulse {
    0%, 100% { opacity: 1; }
    50% { opacity: 0.35; }
  }

  .sl-replay-btn {
    font-size: var(--fs-xs);
    padding: 0.12rem 0.45rem;
    border-radius: 3px;
    background: var(--algo-muted-bg-soft);
    border: 1px dashed color-mix(in srgb, var(--text-med) 25%, transparent);
    color: color-mix(in srgb, var(--text-med) 45%, transparent);
    cursor: not-allowed;
  }
  /* Sprint 22b — enabled state (a replayable row): solid border, brighter
     text, pointer cursor. The `:disabled` rule above stays the fallback
     for a non-replayable row (paper/shadow, running, or no start_params). */
  .sl-replay-btn:not(:disabled) {
    background: var(--algo-muted-bg);
    border: 1px solid color-mix(in srgb, var(--text-med) 35%, transparent);
    color: color-mix(in srgb, var(--algo-slate) 85%, transparent);
    cursor: pointer;
  }
  .sl-replay-btn:not(:disabled):hover { background: var(--white-08); }

  .sl-reason {
    font-size: var(--fs-xs);
    color: color-mix(in srgb, var(--text-med) 50%, transparent);
    font-style: italic;
    padding: 0 0.6rem 0.2rem 0.6rem;
    margin-top: -0.15rem;
  }

  /* Sprint 22b — per-row 409 conflict banner. Mirrors SimulatorPanel.
     svelte's own `_modeConflict` banner colours (var(--c-short)). */
  .sl-conflict {
    font-size: var(--fs-sm);
    color: var(--c-short);
    background: var(--c-short-10);
    border: 1px solid var(--algo-red-40);
    border-radius: 3px;
    padding: 0.3rem 0.5rem;
    margin-top: -0.1rem;
    display: flex;
    align-items: center;
    flex-wrap: wrap;
    gap: 0.4rem;
  }
  .sl-conflict-retry {
    margin-left: auto;
    font-size: var(--fs-xs);
    padding: 0.1rem 0.45rem;
    border-radius: 3px;
    border: 1px solid rgba(248,113,113,0.50);
    background: transparent;
    color: var(--c-short);
    cursor: pointer;
  }
  .sl-conflict-retry:hover { background: var(--c-short-10); }

  /* Sprint 29 — expand/collapse toggle column (leftmost). */
  .sl-col-toggle {
    display: flex;
    align-items: center;
    justify-content: center;
  }
  .sl-expand-btn {
    background: transparent;
    border: none;
    color: color-mix(in srgb, var(--text-med) 55%, transparent);
    cursor: pointer;
    padding: 0.1rem 0.2rem;
    line-height: 1;
  }
  .sl-expand-btn:hover { color: color-mix(in srgb, var(--algo-slate) 85%, transparent); }
  .sl-expand-chevron {
    display: inline-block;
    transition: transform 0.12s ease;
  }
  .sl-expand-chevron-open { transform: rotate(90deg); }
  /* No summary recorded — a muted, non-interactive placeholder, never a
     clickable control that would open onto a broken/empty chart. */
  .sl-expand-none {
    color: color-mix(in srgb, var(--text-med) 25%, transparent);
    cursor: default;
  }

  /* Sprint 29 — expanded detail: win/loss/drawdown/fees stats + the
     completed run's equity curve. A plain block below the row (not a
     grid-template-columns participant), so it's free to just fill the
     row's own rendered width at any viewport, including mobile. */
  .sl-detail {
    display: flex;
    flex-direction: column;
    gap: 0.5rem;
    padding: 0.5rem 0.6rem 0.65rem 0.6rem;
    margin-top: -0.15rem;
    background: rgba(255,255,255,0.025);
    border: 1px solid color-mix(in srgb, var(--text-med) 12%, transparent);
    border-top: none;
    border-radius: 0 0 4px 4px;
  }
  .sl-detail-stats {
    display: flex;
    flex-wrap: wrap;
    gap: 0.9rem;
  }
  .sl-stat {
    display: flex;
    flex-direction: column;
    gap: 0.1rem;
  }
  .sl-stat-label {
    font-size: var(--fs-xs);
    color: color-mix(in srgb, var(--text-med) 55%, transparent);
    text-transform: uppercase;
    letter-spacing: 0.04em;
  }
  .sl-stat-value {
    font-size: var(--fs-sm);
    font-family: var(--font-numeric);
    font-variant-numeric: tabular-nums;
    color: color-mix(in srgb, var(--algo-slate) 90%, transparent);
  }
  .sl-stat-up   { color: var(--c-long); }
  .sl-stat-down { color: var(--c-short); }

  @media (max-width: 640px) {
    .sl-row { grid-template-columns: var(--cw-toggle, 1.2rem) var(--cw-mode, 4.6rem) var(--cw-owner, 5rem) var(--cw-started, 7.5rem) var(--cw-ended, 7.5rem) var(--cw-duration, 4.4rem) var(--cw-orders, 3.4rem) var(--cw-events, 3.4rem) var(--cw-action, 3.6rem); }
  }
</style>
