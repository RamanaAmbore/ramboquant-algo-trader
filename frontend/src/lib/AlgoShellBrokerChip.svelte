<script>
  import { connStatus } from '$lib/stores';
  import { brokerHealthStore } from '$lib/stores';
  import { brokerChipState } from '$lib/data/brokerHealthState.js';
  // `showFailing` — the desktop variant's title names the failing accounts;
  // the mobile variant keeps the shorter text (unchanged from the inline copies).
  let { showFailing = false, onclick } = $props();
  const _loaded  = $derived($connStatus.loaded);
  const _total   = $derived($connStatus.total);
  const _ok      = $derived($connStatus.backendOk);
  const _idleReason = $derived($brokerHealthStore.tickerIdleReason);
  const _chipState = $derived(brokerChipState($brokerHealthStore.worstState, $brokerHealthStore.tickerIdle));
  const _failList = $derived($connStatus.failingAccounts.join(', '));
  const _title = $derived(
    !_ok ? 'Broker status: API unreachable. Click for per-account auth detail.'
    : showFailing && _loaded !== _total ? `Broker status: ${_loaded} / ${_total} loaded. Failing: ${_failList}. Click for per-account auth detail.`
    : _chipState === 'idle' ? `Ticker idle — ${_idleReason || 'market calendar confirms closed'}. Click for per-account auth detail.`
    : showFailing ? `Broker status: ${_loaded} / ${_total} accounts loaded. Click for per-account auth detail.`
    : `Broker status: ${_loaded} / ${_total} loaded. Click for per-account auth detail.`);
</script>

<button class="broker-chip {'broker-chip-' + _chipState}" {onclick} title={_title}>
  <span class="broker-chip-dot" aria-hidden="true"></span>
  {_loaded}/{_total}
</button>

<style>
  /* ── Broker connectivity chip (slice AX) ─────────────────────────
     Ambient navbar chip showing N/M brokers loaded. Green = all
     loaded, amber = partial, red = none, slate = API unreachable.
     Click → /admin/health.
     Operator: "ambient broker-status indicator" — IBKR equivalent. */
  .broker-chip {
    display: inline-flex;
    align-items: center;
    gap: 0.3rem;
    height: 1.4rem;
    padding: 0 0.55rem;
    border-radius: 9999px;
    font-family: var(--font-numeric);
    font-size: var(--fs-sm);
    font-weight: 700;
    letter-spacing: 0.07em;
    cursor: pointer;
    white-space: nowrap;
    outline: none;
    margin-right: 0.3rem;
    transition: background-color 0.08s, filter 0.08s;
  }


  .broker-chip:hover { filter: brightness(1.15); }


  .broker-chip-dot {
    width: 0.4rem;
    height: 0.4rem;
    border-radius: 50%;
    background: currentColor;
  }


  .broker-chip-ok {
    color: var(--c-long);
    background: rgba(74, 222, 128, 0.12);
    border: 1px solid var(--algo-green-text-dim);
  }


  .broker-chip-partial {
    color: var(--c-action);
    background: var(--algo-amber-12);
    border: 1px solid var(--algo-amber-50);
  }


  /* Ticker idle (2026-10-24) — market calendar confirms closed, so the
     KiteTicker WebSocket was never attempted today, by design. Distinct
     neutral/informational treatment (sky, CLAUDE.md's "info" token) —
     deliberately NOT green/amber/red, and NOT .broker-chip-unknown
     (which means "API unreachable", a real failure). No pulse — this is
     expected, not an alert. brokerChipState() in brokerHealthState.js
     only returns 'idle' when worstState isn't 'red' — a genuine red
     account failure always wins the chip color (see that function's
     own precedence docstring). */
  .broker-chip-idle {
    color: var(--algo-sky);
    background: var(--algo-sky-bg);
    border: 1px solid var(--algo-sky-border);
  }


  .broker-chip-down {
    color: var(--c-short);
    background: var(--algo-red-bg-mid);
    border: 1px solid var(--algo-red-border);
    animation: algo-mode-dot 2s ease-in-out infinite;
  }


  .broker-chip-unknown {
    color: var(--algo-dim);
    background: rgba(148, 163, 184, 0.10);
    border: 1px solid rgba(148, 163, 184, 0.40);
  }
  @media (prefers-reduced-motion: reduce) {
    .broker-chip-down { animation: none; }
  }

</style>
