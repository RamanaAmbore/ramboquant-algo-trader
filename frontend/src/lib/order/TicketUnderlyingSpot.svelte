<script>
  /** A1: underlying spot LTP strip shown in the ticket header when a derivative contract is open. */
  import { priceFmt, fixedFmt } from '$lib/format';

  let { rootSym: _rootSym, ltp: _underlyingLtp, change: _underlyingChange } = $props();
</script>

<span class="ot-underlying-spot">
  <span class="ot-underlying-label">{_rootSym}</span>
  <span class="ot-underlying-ltp">{priceFmt(_underlyingLtp)}</span>
  {#if _underlyingChange != null}
    <span class="ot-underlying-chg" class:pos={_underlyingChange >= 0} class:neg={_underlyingChange < 0}>
      {_underlyingChange >= 0 ? '+' : ''}{fixedFmt(_underlyingChange, 2)}%
    </span>
  {/if}
</span>

<style>
  /* A1: underlying spot strip in header middle */
  .ot-underlying-spot {
    display: inline-flex;
    align-items: baseline;
    gap: 0.3rem;
    font-size: var(--fs-sm);
  }
  .ot-underlying-label {
    color: var(--algo-muted);
    text-transform: uppercase;
    letter-spacing: 0.05em;
    font-size: var(--fs-2xs);
    font-weight: 600;
  }
  .ot-underlying-ltp {
    color: var(--algo-slate);
    font-weight: 600;
    font-variant-numeric: tabular-nums;
    font-family: monospace;
  }
  .ot-underlying-chg {
    font-variant-numeric: tabular-nums;
    font-size: var(--fs-xs);
  }
  .ot-underlying-chg.pos { color: var(--algo-green, var(--c-long)); }
  .ot-underlying-chg.neg { color: var(--algo-red, var(--c-short)); }
</style>
