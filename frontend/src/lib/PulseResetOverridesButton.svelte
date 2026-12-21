<script>
  /**
   * "Reset overrides" card-header button extracted from MarketPulse.svelte
   * with its scoped styles. The parent decides when to render it.
   * @type {{ onReset: () => void }}
   */
  let { onReset } = $props();
</script>

<button type="button" class="mp-reset-overrides-btn"
  onclick={onReset}
  title="Reset all group-order and detached-symbol overrides">
  ↻ Reset overrides
</button>

<style>
  /* "Reset overrides" (2026-10-22) — same neutral, non-destructive chrome
     as the draft Cancel button above; resetting group-order/detach state
     is reversible (re-drag/re-detach), not a deletion, so it doesn't get
     the red Clear-button treatment. */
  .mp-reset-overrides-btn {
    background: var(--close-btn-neutral-bg);
    border: none;
    border-radius: 3px;
    color: var(--algo-muted);
    font-size: var(--fs-sm);
    cursor: pointer;
    line-height: 1;
    padding: 2px 8px;
    flex-shrink: 0;
    white-space: nowrap;
  }
  .mp-reset-overrides-btn:hover { color: var(--algo-slate); background: var(--close-btn-neutral-bg-hover); }
</style>
