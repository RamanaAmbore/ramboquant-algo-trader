<script>
  // Legend chips (1σ/2σ default ON, Capture default OFF, persisted): 1σ/2σ band and Capture levels.
  import { decisionPrefs, toggleDecisionPref } from '$lib/payoff/payoffDecisionPrefs.svelte.js';
</script>

<button type="button" class="pd-chip" class:pd-chip-on={decisionPrefs.sigma} data-testid="pd-chip-sigma"
        aria-pressed={decisionPrefs.sigma} onclick={() => toggleDecisionPref('sigma')}
        title="Shade the 1σ / 2σ expected move to expiry (spot ± IV·√(DTE/365))">1σ/2σ</button>
<button type="button" class="pd-chip" class:pd-chip-on={decisionPrefs.capture} data-testid="pd-chip-capture"
        aria-pressed={decisionPrefs.capture} onclick={() => toggleDecisionPref('capture')}
        title="Mark 50% and 90% of max (else expected) profit captured">Capture</button>

<style>
  .pd-chip {
    padding: 0.05rem 0.35rem;
    border-radius: var(--btn-radius);
    background: transparent;
    border: 1px dashed var(--algo-sky-border-soft);
    color: var(--algo-muted);
    font: inherit;
    cursor: pointer;
    user-select: none;
  }
  .pd-chip-on {
    border-style: solid;
    background: var(--algo-sky-bg);
    color: var(--c-sky);
  }
</style>
