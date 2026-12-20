<script>
  // Decision rows for the Payoff stat overlay (Max P/L, BE dist, POP). Each
  // `.ps-row` is `display: contents` so its two cells join the parent's
  // 2-column `.payoff-stats` grid. Label = InfoHint trigger (hideButton).
  import InfoHint from '$lib/InfoHint.svelte';
  import { moneyCompact } from '$lib/data/moneyFmt';
  import { decisionRows } from '$lib/payoff/payoffDecisionStats.js';

  let { decision = null, breakevens = [], spot = null, iv = null, dte = null } = $props();
  const rows = $derived(decisionRows({ decision, breakevens, spot, iv, dte }, moneyCompact));
  let open = $state({ maxpl: false, bedist: false, pop: false });
  /** @type {Record<string, HTMLElement>} */
  let anchors = $state({});
  const toggle = (/** @type {string} */ k) => { open[k] = !open[k]; };
</script>

{#each rows as r (r.key)}
  <div class="ps-row" data-testid={'pd-row-' + r.key}>
    <span class="ps-k" bind:this={anchors[r.key]} role="button" tabindex="0"
          aria-expanded={!!open[r.key]}
          onclick={() => toggle(r.key)}
          onkeydown={(e) => { if (e.key === 'Enter' || e.key === ' ') { e.preventDefault(); toggle(r.key); } }}>{r.label}
      <InfoHint popup hideButton id={'pd-hint-' + r.key} anchor={anchors[r.key]} bind:open={open[r.key]}
        panel title={r.label} text={r.hint} />
    </span>
    <span class="ps-v">{r.value}</span>
  </div>
{/each}

<style>
  .ps-row { display: contents; cursor: pointer; }
  .ps-k {
    color: var(--c-action);
    letter-spacing: 0.08em;
    font-size: var(--fs-sm);
    font-weight: 700;
    opacity: 0.85;
    align-self: center;
  }
  .ps-v {
    text-align: right;
    font-weight: 700;
    font-size: var(--fs-sm);
    color: var(--algo-slate);
    font-variant-numeric: tabular-nums;
    white-space: nowrap;
  }
</style>
