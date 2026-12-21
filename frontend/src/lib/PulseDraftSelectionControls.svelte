<script>
  /**
   * Header controls for the Positions card's draft-row bulk selection
   * (Cancel ✕ + "Clear Selected Drafts (N)"), extracted from
   * MarketPulse.svelte with their scoped styles. The parent renders this
   * only while at least one draft is selected.
   * @type {{ count: number, onCancel: () => void, onClear: () => void }}
   */
  let { count, onCancel, onClear } = $props();
</script>

<button type="button" class="mp-draft-cancel-btn"
  onclick={onCancel}
  title="Exit selection without removing anything">
  ✕
</button>
<button type="button" class="mp-clear-drafts-btn"
  onclick={onClear}
  title="Remove the selected draft position(s) from the Payoff store — not a real broker order">
  Clear Selected Drafts ({count})
</button>

<style>
  /* Header "Clear Selected Drafts (N)" button — Positions card. Same small
     outline-button chrome as HeldOrdersCard's "Release all" button, red
     (--btn-sell-*) since this is a destructive bulk-remove action. Only
     rendered once something is selected (2026-10 round 2), so no
     :disabled state needed any more. */
  .mp-clear-drafts-btn {
    padding: 2px 8px;
    border: 1px solid var(--btn-sell-border);
    color: var(--btn-sell);
    background: transparent;
    border-radius: var(--btn-radius);
    cursor: pointer;
    font-size: var(--fs-sm);
    flex-shrink: 0;
    white-space: nowrap;
  }
  .mp-clear-drafts-btn:hover { background: var(--btn-sell-bg-hi); }
  /* Cancel/✕ — exits selection mode without deleting anything. Neutral
     close-button chrome (same `--close-btn-neutral-bg` tokens PnlAnalysis/
     ShortcutCheatsheet use for their own ✕ buttons), not the destructive
     red of Clear, so the two are visually distinct at a glance. */
  .mp-draft-cancel-btn {
    background: var(--close-btn-neutral-bg);
    border: none;
    border-radius: 3px;
    color: var(--algo-muted);
    font-size: var(--fs-sm);
    cursor: pointer;
    line-height: 1;
    padding: 2px 6px;
    flex-shrink: 0;
  }
  .mp-draft-cancel-btn:hover { color: var(--algo-slate); background: var(--close-btn-neutral-bg-hover); }
</style>
