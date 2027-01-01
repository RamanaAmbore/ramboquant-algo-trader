<script>
  /** Per-account funds pill (Avail margin / Live Cash / Used). Presentational. */
  import { aggFmt } from '$lib/format';
  import { portfolioStore } from '$lib/data/portfolioStore.svelte.js';
  import { LABELS } from '$lib/data/columnLabels.js';
  import { fundsFor } from '$lib/data/fundsAggregate.js';

  // The prop only says WHICH account; every figure is the store's funds element (issue 187).
  let { funds: _scope } = $props();
  const _f = $derived(fundsFor(portfolioStore.funds, _scope.account));
  const _money = (/** @type {number|undefined} */ v) => (v == null ? '—' : `₹${aggFmt(v)}`);
</script>

<div class="ot-funds" class:ot-funds-low={(_f?.avail_margin ?? 0) < 0}
     class:ot-funds-stale={_f?.account_stale === true}
     title={(_scope.account === 'TOTAL'
       ? 'Sum across every loaded broker account'
       : `Funds for ${_scope.account}`)
       + (_f?.account_stale === true ? ' — STALE (last known-good, not a live read)' : '')}>
  {#if _scope.account === 'TOTAL'}
    <span class="ot-funds-k">Total</span>
  {/if}
  {#if _f?.account_stale === true}
    <span class="ot-funds-k ot-funds-stale-badge">STALE</span>
  {/if}
  <span class="ot-funds-k">Avail margin</span>
  <span class="ot-funds-v">{_money(_f?.avail_margin)}</span>
  <span class="ot-funds-sep">·</span>
  <span class="ot-funds-k">{LABELS.liveCash}</span>
  <span class="ot-funds-v">{_money(_f?.cash)}</span>
  {#if (_f?.used_margin ?? 0) > 0}
    <span class="ot-funds-sep">·</span>
    <span class="ot-funds-k">Used</span>
    <span class="ot-funds-v">{_money(_f?.used_margin)}</span>
  {/if}
</div>

<style>
  /* Funds pill — appears under the Account input. Compact 12px-ish
     row of `Avail margin ₹X · Live Cash ₹Y · Used ₹Z`. Sky-blue tint to
     read as info, flips red when margin goes negative (margin debt
     — the operator's about to get a Kite rejection). */
  .ot-funds {
    display: flex;
    flex-wrap: wrap;
    align-items: baseline;
    gap: 0.3rem 0.4rem;
    margin-top: 0.4rem;
    padding: 0.3rem 0.5rem;
    border-radius: 3px;
    background: var(--algo-sky-bg-soft);
    border: 1px solid rgba(125,211,252,0.25);
    font-family: var(--font-numeric);
    font-size: var(--fs-lg);
    line-height: 1.2;
  }
  .ot-funds-k {
    color: var(--text-muted);
    font-size: var(--fs-md);
    letter-spacing: 0.04em;
    text-transform: uppercase;
  }
  .ot-funds-v {
    color: var(--algo-slate);
    font-weight: 600;
    font-variant-numeric: tabular-nums;
  }
  .ot-funds-sep {
    color: var(--text-muted);
    opacity: 0.5;
  }
  .ot-funds-low {
    background: var(--c-short-10);
    border-color: var(--algo-red-35);
  }
  .ot-funds-low .ot-funds-v { color: var(--c-short); }
  /* Stale funds row (2026-09 real-money fix) — the matched account's row
     carries backend-substituted last-known-good values (broker circuit-
     breaker open at fetch time), not a live read. Amber dashed border +
     reduced opacity, matching the STALE convention used elsewhere
     (BrokerHealthBadge, PositionStrip's .ps-stale) without inventing a
     new palette. Can combine with .ot-funds-low (negative margin AND
     stale) — both classes apply independently. */
  .ot-funds-stale {
    opacity: 0.75;
    border-style: dashed;
    border-color: var(--algo-amber-45);
  }
  .ot-funds-stale-badge {
    color: var(--c-action);
    font-weight: 700;
  }
</style>
