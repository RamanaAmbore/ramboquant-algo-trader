<!--
  SessionsList — history of every past AND current paper / shadow / sim /
  replay session (Sprint 22a). Generalizes RecordingsPanel.svelte's
  sim-only "Replays tab" convention (same table/row/empty-state shape,
  `fmtTsIST` date formatting) to cover every non-live execution mode,
  not just recorded sim runs.

  Purely informational for now — no "replay this session" action yet
  (that's Sprint 22b). The disabled placeholder button below reserves
  the layout so a later sprint doesn't have to reshuffle columns.

  Read-only: fetches GET /api/admin/execution/sessions via
  `fetchModeSessions()` (api.js) and renders. Polled on a slow cadence
  via `visibleInterval` so a background tab doesn't burn requests.
-->
<script>
  import { onMount, onDestroy } from 'svelte';
  import CardHeader from '$lib/CardHeader.svelte';
  import EmptyState from '$lib/EmptyState.svelte';
  import LoadingSkeleton from '$lib/LoadingSkeleton.svelte';
  import { visibleInterval } from '$lib/stores';
  import { fmtTsIST } from '$lib/dateFormat.js';
  import { fetchModeSessions } from '$lib/api';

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
    _pollStop = visibleInterval(() => { _load(); }, 15000);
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
</script>

<section class="sl-card">
  <CardHeader title="Sessions" showControls={false} detectOverflow={false}>
    {#snippet left()}
      <span class="sl-count">{sessions?.length ?? 0} shown</span>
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
    <div class="sl-table">
      <div class="sl-row sl-row-head">
        <span class="sl-col-mode">Mode</span>
        <span class="sl-col-owner">Owner</span>
        <span class="sl-col-started">Started</span>
        <span class="sl-col-ended">Ended</span>
        <span class="sl-col-duration">Duration</span>
        <span class="sl-col-orders">Orders</span>
        <span class="sl-col-events">Events</span>
        <span class="sl-col-action"></span>
      </div>
      {#each sessions as s (s.id)}
        {@const isActive = s.ended_at == null}
        <div class="sl-row" class:sl-row-active={isActive}>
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
            <!-- Placeholder for Sprint 22b's "Replay this session" action.
                 Intentionally disabled and wired to nothing yet — reserves
                 the column so the layout doesn't shift later. -->
            <button type="button" class="sl-replay-btn" disabled
                    title="Replay-from-session — coming in a later sprint">
              Replay
            </button>
          </span>
        </div>
        {#if s.end_reason}
          <div class="sl-reason">{s.end_reason}</div>
        {/if}
      {/each}
    </div>
  {/if}
</section>

<style>
  .sl-card {
    background: linear-gradient(180deg, rgba(20,30,55,0.55) 0%, rgba(12,18,38,0.55) 100%);
    border: 1px solid rgba(180,200,230,0.12);
    border-radius: 6px;
    padding: 0.7rem 0.85rem;
    margin: 0.7rem 0;
    display: flex;
    flex-direction: column;
    gap: 0.55rem;
  }
  .sl-count {
    font-size: var(--fs-sm);
    color: rgba(180,200,230,0.65);
    font-family: var(--font-numeric);
  }
  .sl-refresh {
    margin-left: auto;
    background: rgba(126,151,184,0.10);
    border: 1px solid rgba(180,200,230,0.25);
    color: color-mix(in srgb, var(--algo-slate) 85%, transparent);
    border-radius: 4px;
    padding: 0.18rem 0.5rem;
    font-size: var(--fs-lg);
    cursor: pointer;
  }
  .sl-refresh:hover { background: rgba(255,255,255,0.08); }
  .sl-refresh:disabled { opacity: 0.45; cursor: not-allowed; }

  .sl-err {
    font-size: var(--fs-sm);
    color: #fca5a5;
    padding: 0.3rem 0.5rem;
    background: var(--c-short-10);
    border: 1px solid rgba(248,113,113,0.30);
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
    grid-template-columns: 5.2rem 6rem 8.5rem 8.5rem 5rem 4rem 4rem 4.2rem;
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
    border: 1px solid rgba(180,200,230,0.12);
    border-radius: 4px;
    background: rgba(255,255,255,0.03);
    font-family: var(--font-numeric);
    font-size: var(--fs-sm);
    color: rgba(200,216,240,0.85);
  }
  .sl-row-head {
    background: transparent;
    border: none;
    padding: 0 0.5rem;
    color: rgba(180,200,230,0.55);
    font-size: var(--fs-xs);
    letter-spacing: 0.04em;
    text-transform: uppercase;
    font-weight: 600;
  }
  .sl-row-active {
    border-color: rgba(74,222,128,0.40);
    background: rgba(74,222,128,0.06);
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
    box-shadow: 0 0 0 2px rgba(74,222,128,0.18);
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
    background: rgba(126,151,184,0.08);
    border: 1px dashed rgba(180,200,230,0.25);
    color: rgba(180,200,230,0.45);
    cursor: not-allowed;
  }

  .sl-reason {
    font-size: var(--fs-xs);
    color: rgba(180,200,230,0.5);
    font-style: italic;
    padding: 0 0.6rem 0.2rem 0.6rem;
    margin-top: -0.15rem;
  }

  @media (max-width: 640px) {
    .sl-row { grid-template-columns: 4.6rem 5rem 7.5rem 7.5rem 4.4rem 3.4rem 3.4rem 3.6rem; }
  }
</style>
