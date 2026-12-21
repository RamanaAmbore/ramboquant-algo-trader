<script>
  let { persistMode, onFlip } = $props();
</script>

<button class="persist-chip persist-chip-{persistMode}"
        onclick={onFlip}
        title={persistMode === 'soft'
          ? 'SOFT bypass: every read skips cache + DB, hits broker, writes back. Click to restore normal mode.'
          : 'HARD bypass: soft + ticker recycle on transition. Click to restore normal mode.'}>
  <svg width="9" height="9" viewBox="0 0 12 12" fill="none"
       stroke="currentColor" stroke-width="1.6" stroke-linecap="round"
       stroke-linejoin="round" aria-hidden="true">
    <path d="M1 6a5 5 0 0 1 9-3" />
    <path d="M10 1v3h-3" />
    <path d="M11 6a5 5 0 0 1-9 3" />
    <path d="M2 11V8h3" />
  </svg>
  BYPASS · {persistMode.toUpperCase()}
</button>

<style>
  /* ── Persistence bypass chip (slice AK) ───────────────────────────
     Pill-shaped chip with mode-specific colours so SOFT (amber,
     recoverable) and HARD (red, includes ticker recycle)
     read at a glance. Click flips back to OFF — the operator's
     "I forgot I was in bypass" recovery affordance. */
  .persist-chip {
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
    animation: algo-mode-dot 2s ease-in-out infinite;
  }


  .persist-chip:hover { filter: brightness(1.15); }


  .persist-chip-soft {
    color: var(--c-action);
    background: var(--algo-amber-12);
    border: 1px solid var(--algo-amber-50);
  }


  .persist-chip-hard {
    color: var(--c-short);
    background: var(--algo-red-bg-mid);
    border: 1px solid var(--algo-red-border);
  }
  @media (prefers-reduced-motion: reduce) {
    .persist-chip { animation: none; }
  }

</style>
