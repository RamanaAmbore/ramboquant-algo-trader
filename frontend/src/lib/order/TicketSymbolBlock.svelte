<script>
  /**
   * Quick-row Symbol chip + bare-underlying Expiry / Strike / CE-PE pickers +
   * resolved-contract chip. Renders as direct children of the parent's
   * `.ot-row-quick` flex row (fragment root, no wrapper). The picks are
   * $bindable so OrderTicket.svelte stays the single owner of the state.
   */
  import Select from '$lib/Select.svelte';
  import { fmtStrike } from '$lib/data/strikeFmt.js';

  let {
    symbolHidden, symbol, exchange, kind, lotSize: _lotSize,
    isBareUnderlying: _isBareUnderlying, expiryChoices: _expiryChoices,
    strikeChoices: _strikeChoices, wantsOpt: _wantsOpt, resolvedSymbol: _resolvedSymbol,
    pickedExpiry = $bindable(), pickedStrike = $bindable(), pickedOptType = $bindable(),
  } = $props();
</script>

{#if !symbolHidden}
  <div class="ot-quick-block">
    <span class="ot-label">Symbol</span>
    <span class="ot-sym-chip" title={`${exchange || '?'} · ${kind}${_lotSize ? ' · lot ' + _lotSize : ''}`}>
      {symbol || '—'}
    </span>
  </div>
{/if}
{#if _isBareUnderlying}
  <div class="ot-quick-block">
    <span class="ot-label">Expiry</span>
    {#if _expiryChoices.length}
      <Select
        bind:value={pickedExpiry}
        ariaLabel="Expiry"
        options={_expiryChoices.map(e => ({ value: e, label: e.slice(5) }))} />
    {:else}
      <span class="ot-sym-chip">—</span>
    {/if}
  </div>
  {#if _wantsOpt}
    <div class="ot-quick-block">
      <span class="ot-label">Strike</span>
      {#if _strikeChoices.length}
        <Select
          value={String(pickedStrike)}
          onValueChange={(v) => { pickedStrike = Number(v); }}
          ariaLabel="Strike"
          options={_strikeChoices.map(k => ({ value: String(k), label: fmtStrike(k) }))} />
      {:else}
        <span class="ot-sym-chip">—</span>
      {/if}
    </div>
    <div class="ot-quick-block">
      <span class="ot-label">CE / PE</span>
      <div class="ot-side-toggle ot-side-toggle-compact">
        <button type="button" class="ot-side-btn"
          class:on={pickedOptType === 'CE'}
          onclick={() => { pickedOptType = 'CE'; pickedStrike = ''; }}>CE</button>
        <button type="button" class="ot-side-btn"
          class:on={pickedOptType === 'PE'}
          onclick={() => { pickedOptType = 'PE'; pickedStrike = ''; }}>PE</button>
      </div>
    </div>
  {/if}
  <!-- Resolved contract chip — confirms what tradingsymbol the
       picks would submit. Reads "Resolving…" until the
       instruments cache hits the right combo. -->
  <div class="ot-quick-block">
    <span class="ot-label">Resolved</span>
    <span class="ot-sym-chip" class:ot-sym-chip-warn={!_resolvedSymbol}>
      {_resolvedSymbol || 'Resolving…'}
    </span>
  </div>
{/if}

<style>
  .ot-quick-block {
    display: flex;
    flex-direction: column;
    gap: 0.18rem;
    flex: 1 1 0;
    min-width: 0;
  }
  .ot-label {
    display: block;
    font-size: var(--fs-sm);
    color: var(--c-action);
    text-transform: uppercase;
    letter-spacing: 0.08em;
    font-weight: 700;
    margin-bottom: 0.18rem;
    opacity: 0.85;
  }
  /* Symbol display chip — read-only label showing the symbol from
     SymbolPanel's shared picker. Operator picks the symbol once at
     the shell level; this chip mirrors it inside the ticket form
     so the operator can confirm what they're trading without
     leaving the entry fields. */
  .ot-sym-chip {
    display: inline-flex;
    align-items: center;
    padding: 0.22rem 0.5rem;
    background: var(--c-action-14);
    border: 1px solid var(--algo-amber-45);
    border-radius: 3px;
    color: var(--algo-amber-text);
    font-family: var(--font-numeric);
    font-size: var(--fs-md);
    font-weight: 800;
    letter-spacing: 0.03em;
    text-transform: uppercase;
    white-space: nowrap;
    overflow: hidden;
    text-overflow: ellipsis;
  }
  /* Warn state for the resolved-contract chip — fires when the
     bare-mode pickers haven't yet built a valid tradingsymbol. */
  .ot-sym-chip-warn {
    background: rgba(248, 113, 113, 0.08);
    border-color: var(--algo-red-35);
    color: var(--c-short);
  }
  /* CE/PE picker's own local copy of .ot-side-toggle-compact — Svelte
     CSS is component-scoped, so this needs its own rule set distinct
     from SideToggle.svelte's copy (which drives BUY/SELL). Sized off
     the shared --ctl-h / --ctl-fs tokens (declared on .ot-modal above)
     for height/font-size parity with Select, SideToggle, and the
     footer side button. */
  .ot-side-toggle-compact {
    display: inline-flex;
    width: 100%;
    height: var(--ctl-h, 1.55rem);
    min-height: var(--ctl-h, 1.55rem);
    border-radius: 3px;
    overflow: hidden;
    background: var(--white-04);
    border: 1px solid rgba(255, 255, 255, 0.18);
    box-sizing: border-box;
  }
  .ot-side-toggle-compact .ot-side-btn {
    flex: 1 1 0;
    padding: 0;
    background: transparent;
    border: 0;
    color: var(--algo-dim);
    font-family: var(--font-numeric);
    font-size: var(--ctl-fs, var(--fs-sm));
    font-weight: 800;
    letter-spacing: 0.04em;
    line-height: 1;
    cursor: pointer;
    transition: background 0.12s, color 0.12s;
  }
  .ot-side-toggle-compact .ot-side-btn:hover:not(.on):not([disabled]) {
    background: var(--white-06);
    /* A3 (2026-09 audit) — was flat hex #cbd5e1; now var(--algo-slate). */
    color: var(--algo-slate);
  }
  /* .ot-side-toggle-compact .ot-side-btn.ot-side-buy.on / .ot-side-sell.on
     (the BUY/SELL variant) lives in SideToggle.svelte's own scope — that
     component owns the green/red side semantics.
     This file's own copy of .ot-side-toggle-compact only ever renders
     the CE/PE picker (plain .ot-side-btn, no .ot-side-buy/.ot-side-sell
     modifier — see the bare-underlying picker markup above), which had
     NO selected-state rule at all: the sibling :hover:not(.on) rule
     above made the selected CE/PE pill the only one that didn't respond
     to hover, and the picked option was visually indistinguishable from
     the unpicked one. Amber treatment (not green/red — CE/PE isn't a
     buy/sell choice) matches the same "on" language already used for
     .ot-chase-label.on / .ot-draft-label.on elsewhere in this file. */
  .ot-side-toggle-compact .ot-side-btn.on {
    background: var(--algo-amber-bg-hover);
    color: var(--c-action);
    box-shadow: inset 0 0 0 1px var(--algo-amber-border);
  }
</style>
