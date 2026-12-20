<script>
  /**
   * SessionOwnershipBanner — persistent, site-wide strip announcing that
   * SOME operator (including possibly the viewer) currently holds the
   * system-wide non-live execution session (sim / replay / paper /
   * shadow — see `ExecutionController.set_mode()`'s "unified exclusivity
   * domain" design decision, backend/api/routes/execution.py).
   *
   * Distinct from SimulatorPanel.svelte / ReplayPanel.svelte's own 409
   * conflict banners: those only render while the operator is actively
   * on /admin/execution. This one is mounted once at the (algo) layout
   * root (next to ImpersonationBanner) so it is visible from EVERY
   * page — including to an operator who never opened the sandbox
   * panels at all and would otherwise have no idea a non-live session
   * is running.
   *
   * Offers exactly two actions:
   *   Close   — ends the session, nothing new starts.
   *   Restart — ends it, then immediately starts a fresh one with the
   *             SAME parameters (sim: same scenario/seed/etc via
   *             sessionRestart.js; replay: same date range/symbols/etc;
   *             paper/shadow: no extra parameters beyond the mode
   *             itself, so Restart is Close-then-reopen-the-same-mode).
   *
   * Deliberately NOT a third "replay a past session" action (reusing a
   * session's own recorded history) — that is a future sprint's job.
   *
   * `session` is the `{mode, owner, started_at}|null` struct from
   * `GET /api/admin/execution/mode`'s `session` field (Sprint 15). The
   * parent ((algo)/+layout.svelte) owns the poll (`loadMode()`, every
   * 30s via `visibleInterval`) and passes it down + an `onRefresh`
   * callback so there is exactly ONE GET /mode poller, not two racing
   * ones — this component never fetches the mode endpoint itself.
   */
  import { authStore } from '$lib/stores';
  import { logTimeIst } from '$lib/stores';
  import {
    fetchSimStatus, stopSim, startSim,
    fetchReplayStatus, stopReplay, startReplay,
    setExecutionMode,
  } from '$lib/api';
  import { simRestartPayload, replayRestartPayload } from '$lib/data/sessionRestart.js';
  import { toast } from '$lib/data/toastStore.svelte.js';

  /** @type {{ session: {mode:string, owner:string|null, started_at:string|null} | null, onRefresh: () => Promise<void> | void }} */
  let { session, onRefresh } = $props();

  // 409 session-conflict surfacing for THIS banner's own Close/Restart
  // actions — a DIFFERENT third party can race in between the
  // operator's click and the server's response. Same `_modeConflict`/
  // `_forceStart` convention SimulatorPanel.svelte/ReplayPanel.svelte
  // already established for the identical "409 — take over?" situation
  // (reused verbatim, same field shapes, so there is one learned
  // pattern for "take over a sim/replay/paper/shadow session" across
  // every surface that offers it).
  let _modeConflict = $state(/** @type {string | null} */ (null));
  let _forceStart    = $state(false);
  let _busy          = $state(false);
  /** Which action to retry when the operator clicks "Force & retry"
   *  after a 409 — the only two actions this banner offers. */
  let _lastAction    = $state(/** @type {'close' | 'restart' | null} */ (null));

  // Render-friendly "started by you" when the viewer's own JWT `sub`
  // (== username, see backend/api/routes/auth.py's login handler)
  // matches the session's owner — never implies a conflict with
  // oneself, per this sprint's own requirement, while still reminding
  // the operator a session is running.
  const _isOwn = $derived(
    !!session && !!$authStore.user?.username && session.owner === $authStore.user.username
  );

  /** @param {any} e @param {string} fallback @param {'close'|'restart'} action */
  function _handleFailure(e, fallback, action) {
    if (e?.status === 409) {
      // Untruncated backend detail text (e.fullMessage), not the
      // ~35-char clamped `e.message` — same read order
      // SimulatorPanel.svelte/ReplayPanel.svelte already use.
      _modeConflict = e.fullMessage || e.detail || e.message || 'Session already active.';
      _lastAction = action;
    } else {
      toast.error(e?.message || fallback);
    }
  }

  async function closeSession() {
    if (!session || _busy) return;
    _busy = true;
    _modeConflict = null;
    try {
      if (session.mode === 'sim') {
        await stopSim();
      } else if (session.mode === 'replay') {
        await stopReplay();
      } else {
        // paper / shadow — no driver object to stop; IDLE
        // unconditionally releases the system-wide session server-side
        // (execution.py's `idle` branch calls release_mode_session()
        // with no ownership check) and never 409s today, but this is
        // still routed through the same try/catch for defensiveness
        // should that ever change.
        await setExecutionMode('idle', { force: _forceStart });
      }
      _forceStart = false;
    } catch (e) {
      _handleFailure(e, 'Failed to close session.', 'close');
    } finally {
      _busy = false;
      await onRefresh?.();
    }
  }

  async function restartSession() {
    if (!session || _busy) return;
    _busy = true;
    _modeConflict = null;
    const mode = session.mode;
    try {
      if (mode === 'sim') {
        // Read the CURRENT snapshot's real parameters BEFORE closing —
        // Restart must never silently change them.
        const snap = await fetchSimStatus();
        const plan = simRestartPayload(snap);
        if (plan.ok === false) {
          toast.error(plan.reason);
          return;
        }
        await stopSim();
        await startSim(plan.scenario, plan.rate_ms, { ...plan.opts, force: _forceStart });
      } else if (mode === 'replay') {
        const snap = await fetchReplayStatus();
        const plan = replayRestartPayload(snap);
        if (plan.ok === false) {
          toast.error(plan.reason);
          return;
        }
        await stopReplay();
        await startReplay({ ...plan.payload, force: _forceStart });
      } else {
        // paper / shadow — Restart has no extra parameters to carry
        // forward beyond the mode itself: Close (idle, never 409s)
        // then reopen the SAME mode.
        await setExecutionMode('idle');
        await setExecutionMode(mode, { force: _forceStart });
      }
      _forceStart = false;
    } catch (e) {
      _handleFailure(e, 'Failed to restart session.', 'restart');
    } finally {
      _busy = false;
      await onRefresh?.();
    }
  }

  function retryWithForce() {
    _forceStart = true;
    _modeConflict = null;
    if (_lastAction === 'close') closeSession();
    else restartSession();
  }
</script>

{#if session}
  <div class="sob-banner" role="status" data-mode={session.mode}>
    <span class="sob-dot" aria-hidden="true"></span>
    <span class="sob-text">
      <strong>{session.mode.toUpperCase()}</strong> running — started by
      <strong>{_isOwn ? 'you' : (session.owner || 'unknown')}</strong>
      {#if session.started_at}
        at {logTimeIst(session.started_at).slice(0, 5)}
      {/if}
    </span>
    {#if _modeConflict}
      <span class="sob-conflict">{_modeConflict}</span>
      <button type="button" class="sob-btn sob-btn-force" disabled={_busy}
              onclick={retryWithForce}>
        Force &amp; retry
      </button>
    {:else}
      <button type="button" class="sob-btn" disabled={_busy} onclick={closeSession}>
        {_busy ? '…' : 'Close'}
      </button>
      <button type="button" class="sob-btn sob-btn-primary" disabled={_busy}
              onclick={restartSession}>
        {_busy ? '…' : 'Restart'}
      </button>
    {/if}
  </div>
{/if}

<style>
  /* Mirrors ImpersonationBanner.svelte's own sticky-flow pattern
     (position:sticky, not demo-banner's position:fixed) — deliberately
     simpler so this new banner doesn't need to extend demo-banner's
     fragile `:has()` cascade (which pushes .page-header/.algo-content
     down to avoid overlapping a FIXED element). `isDemo` requires
     `!$authStore.user` while this banner only ever renders for
     `$authStore.user` — the two can never show at once, so no stacking
     rule is needed between them either. */
  .sob-banner {
    position: sticky;
    top: 0;
    z-index: var(--z-banner-under);   /* just under ImpersonationBanner's 250 so a support
                        session impersonating another operator always
                        reads first */
    width: 100%;
    background: rgba(15, 23, 42, 0.97);
    border-bottom: 1px solid rgba(74, 222, 128, 0.35);
    color: rgba(226, 232, 240, 0.92);
    padding: 0.4rem 0.9rem;
    display: flex;
    align-items: center;
    gap: 0.6rem;
    font-family: var(--font-numeric);
    font-size: var(--fs-md);
    box-shadow: 0 1px 4px rgba(0, 0, 0, 0.12);
  }
  .sob-banner[data-mode='sim'],
  .sob-banner[data-mode='replay'] { border-bottom-color: rgba(74, 222, 128, 0.35); }
  .sob-banner[data-mode='paper']  { border-bottom-color: rgba(125, 211, 252, 0.35); }
  .sob-banner[data-mode='shadow'] { border-bottom-color: rgba(251, 146, 60, 0.35); }

  .sob-dot {
    flex-shrink: 0;
    width: 0.4rem;
    height: 0.4rem;
    border-radius: 50%;
    background: var(--c-long);
    box-shadow: 0 0 0 2px var(--algo-green-18);
  }
  .sob-banner[data-mode='paper']  .sob-dot { background: var(--c-sky); }
  .sob-banner[data-mode='shadow'] .sob-dot { background: var(--algo-orange); }

  .sob-text { flex: 1; line-height: 1.3; }
  .sob-text strong { color: var(--c-action); font-weight: 700; }

  .sob-conflict {
    flex: 1;
    color: var(--c-short);
    font-weight: 600;
  }

  .sob-btn {
    flex-shrink: 0;
    background: rgba(148, 163, 184, 0.14);
    border: 1px solid rgba(148, 163, 184, 0.35);
    color: rgba(226, 232, 240, 0.92);
    border-radius: 0.25rem;
    padding: 0.2rem 0.65rem;
    font-size: var(--fs-md);
    font-weight: 600;
    cursor: pointer;
    transition: background 0.1s;
  }
  .sob-btn:hover:not(:disabled) { background: rgba(148, 163, 184, 0.24); }
  .sob-btn:disabled { opacity: 0.6; cursor: default; }
  .sob-btn-primary {
    background: rgba(74, 222, 128, 0.16);
    border-color: var(--algo-green-45);
    color: var(--c-long);
  }
  .sob-btn-primary:hover:not(:disabled) { background: rgba(74, 222, 128, 0.26); }
  .sob-btn-force {
    background: rgba(248, 113, 113, 0.16);
    border-color: var(--algo-red-45);
    color: var(--c-short);
  }
  .sob-btn-force:hover:not(:disabled) { background: rgba(248, 113, 113, 0.26); }

  @media (max-width: 640px) {
    .sob-banner { font-size: var(--fs-sm); padding: 0.35rem 0.6rem; gap: 0.4rem; }
    .sob-text { font-size: var(--fs-sm); }
  }
</style>
