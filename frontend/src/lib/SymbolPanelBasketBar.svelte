<script>
  // SymbolPanelBasketBar — shell-level basket bar extracted verbatim from
  // SymbolPanel.svelte (no behaviour change). Per-leg pills (B/S · sym · lots
  // stepper · limit · account · ×) plus the multi-account margin strip.
  // All state stays in SymbolPanel; this component only renders it and calls
  // back through the supplied handlers.
  import LegLabel from '$lib/LegLabel.svelte';
  import Select from '$lib/Select.svelte';
  import { aggFmt as aggFmtMargin, qtyFmt } from '$lib/format';
  import { isOptionSymbol, isFutureSymbol } from '$lib/data/decomposeSymbol.js';

  /** @type {{
   *   basketLegs: any[],
   *   basketSubmitting: boolean,
   *   basketResultMsg: string,
   *   _basketMarginRows: any[],
   *   _sharedAccount: string,
   *   _scopedAccounts: string[],
   *   focusedLegKey: string|null,
   *   _legNeedsDepth: (leg: any) => boolean,
   *   removeBasketLeg: (i: number) => void,
   *   updateLegByKey: (key: string, fn: (b: any) => any) => void,
   *   onFocusLeg: (key: string) => void,
   * }} */
  let {
    basketLegs,
    basketSubmitting,
    basketResultMsg,
    _basketMarginRows,
    _sharedAccount,
    _scopedAccounts,
    focusedLegKey,
    _legNeedsDepth,
    removeBasketLeg,
    updateLegByKey,
    onFocusLeg,
  } = $props();
</script>

<div class="oes-basket-bar">
  <!-- Per-account margin strip — shown when basket spans >1 account.
       Single-account baskets keep using the existing common-footer
       margin pill so behaviour is unchanged for the typical case. -->
  {#if _basketMarginRows.length > 1}
    <div class="oes-basket-margin-strip">
      {#each _basketMarginRows as row (row.account)}
        {@const _after = row.available - row.required}
        {@const _cls = row.error ? 'bms-row-err' : row.shortfall > 0 ? 'bms-row-short' : _after < row.required * 0.1 ? 'bms-row-warn' : 'bms-row-ok'}
        <span class="bms-row {_cls}" title={row.error || `${row.account}: Required ₹${aggFmtMargin(row.required)} · Available ₹${aggFmtMargin(row.available)} · After ₹${aggFmtMargin(_after)}`}>
          <span class="bms-acct">{row.account}</span>
          {#if row.error}
            <span class="bms-err">{row.error.slice(0, 30)}</span>
          {:else}
            <span class="bms-kv"><span class="bms-k">Req</span><span class="bms-v">₹{aggFmtMargin(row.required)}</span></span>
            <span class="bms-kv"><span class="bms-k">Avail</span><span class="bms-v">₹{aggFmtMargin(row.available)}</span></span>
            <span class="bms-kv {row.shortfall > 0 ? 'bms-kv-short' : ''}"><span class="bms-k">After</span><span class="bms-v">₹{aggFmtMargin(_after)}</span></span>
          {/if}
        </span>
      {/each}
    </div>
  {/if}
  <div class="oes-basket-pills" role="list">
    {#each basketLegs as leg, i (leg.key)}
      {@const _legAcct = leg.account || _sharedAccount || ''}
      {@const _isFocused = !!(focusedLegKey != null && focusedLegKey === leg.key)}
      <!-- svelte-ignore a11y_no_noninteractive_element_interactions -->
      <!-- Basket pill is a compound widget: the <span role="listitem">
           contains interactive button children and also responds to
           click/keydown to set this leg as "focused" (drives
           `_chainMktExch`'s per-leg market-open badge). Keyboard
           handler is already attached; the listitem role is
           intentional for AT. -->
      <span data-sym={leg.sym} class="oes-basket-pill oes-basket-pill-{leg.side === 'BUY' ? 'buy' : 'sell'} oes-basket-pill-type-{isOptionSymbol(leg.sym) ? (/PE$/i.test(leg.sym) ? 'pe' : 'ce') : isFutureSymbol(leg.sym) ? 'fut' : 'eq'}"
            class:is-disabled={basketSubmitting}
            class:is-focused={_isFocused}
            role="listitem"
            title={_isFocused
              ? 'Focused — this leg\'s exchange drives the market-open badge. Click another pill to swap.'
              : 'Click to focus this leg. Click × to remove.'}
            onclick={(e) => {
              // Don't focus when the click bubbled from a child
              // interactive element (×, stepper, account select,
              // limit input). The target check covers all of
              // them — buttons + inputs + selects.
              const tgt = /** @type {HTMLElement} */ (e.target);
              if (tgt?.closest('button, input, select, label')) return;
              onFocusLeg(leg.key);
            }}
            onkeydown={(e) => {
              if (e.key === 'Enter' || e.key === ' ') {
                const tgt = /** @type {HTMLElement} */ (e.target);
                if (tgt?.closest('button, input, select, label')) return;
                e.preventDefault();
                onFocusLeg(leg.key);
              }
            }}>
        <span class="oes-basket-pill-side">{leg.side === 'BUY' ? 'B' : 'S'}</span>
        <span class="oes-basket-pill-sym"><LegLabel sym={leg.sym} compact={true} /></span>
        <button type="button" class="oes-basket-pill-step"
                title={(leg.lots || 1) - 1 <= 0 ? 'Remove leg from basket' : 'Decrease lots'}
                disabled={basketSubmitting}
                onclick={() => {
                  // Stepping to 0 (or below) removes the leg outright —
                  // matches Chain's own strike +/- (_netAgainstBasket in
                  // OptionChainTab.svelte), which already does this.
                  // Same removeBasketLeg(i) the × button calls (:2701).
                  if ((leg.lots || 1) - 1 <= 0) { removeBasketLeg(i); return; }
                  updateLegByKey(leg.key, b => ({ ...b, lots: (b.lots || 1) - 1 }));
                }}>−</button>
        <span class="oes-basket-pill-lots">{leg.lots || 1}</span>
        <button type="button" class="oes-basket-pill-step"
                title="Increase lots"
                disabled={basketSubmitting}
                onclick={() => updateLegByKey(leg.key, b => ({ ...b, lots: (b.lots || 1) + 1 }))}>+</button>
        {#if leg.lotSize > 1}
          <span class="oes-basket-pill-qty">× {leg.lotSize} = {qtyFmt((leg.lots || 1) * leg.lotSize)}</span>
        {/if}
        <!-- Per-leg limit price — editable so operator can submit
             outside market hours when bid/ask hasn't pre-filled. -->
        <span class="oes-basket-pill-limit-wrap"
              title={_legNeedsDepth(leg)
                ? (!(Number(leg.limit) > 0)
                    ? 'Set a limit price to submit'
                    : 'Waiting for market depth (bid/ask) for this strike')
                : `Limit ₹${leg.limit}`}>
          <span class="oes-basket-pill-limit-prefix">₹</span>
          <input type="number"
                 class="oes-basket-pill-limit"
                 class:oes-basket-pill-limit-warn={_legNeedsDepth(leg)}
                 disabled={basketSubmitting}
                 min="0"
                 step="0.05"
                 value={leg.limit ?? 0}
                 oninput={(e) => {
                   const v = parseFloat(/** @type {HTMLInputElement} */ (e.currentTarget).value) || 0;
                   updateLegByKey(leg.key, b => ({ ...b, limit: v }));
                 }} />
        </span>
        <!-- Per-leg account picker — operator: "I should be able to
             place order from different accounts by selecting account
             for each order adding them to basket and place order".
             Switched from native `<select>` to the platform's
             custom `<Select>` component to follow the CLAUDE.md
             convention (no native popups anywhere in the algo
             surfaces). Same updateLegByKey reassignment pattern
             so the each-block iteration variable picks up the
             new value through basketLegs replacement. -->
        {#if _scopedAccounts.length > 1}
          <span class="oes-basket-pill-acct-wrap"
                title="Route this leg through this broker account">
            <Select
              value={_legAcct}
              onValueChange={(v) => {
                const _v = String(v || '');
                updateLegByKey(leg.key, b => ({ ...b, account: _v }));
              }}
              options={_scopedAccounts.map(a => ({ value: a, label: a }))}
              ariaLabel="Leg account" />
          </span>
        {:else if _legAcct}
          <span class="oes-basket-pill-acct-static" title="Routing account (single broker loaded)">{_legAcct}</span>
        {/if}
        <!-- BRACKET per-leg chip, WING pill, and per-leg override
             editor removed entirely — T3.3, bracket-removal. See
             CLAUDE.md's "Order Ticket / Bracket-template re-wire"
             history for the feature this used to render. -->
        <button type="button" class="oes-basket-pill-remove"
                title="Remove leg from basket"
                disabled={basketSubmitting}
                onclick={() => removeBasketLeg(i)}>×</button>
      </span>
    {/each}
  </div>
  <!-- Operator: "clear submit basket area duplicates common
       buttons". Dropped .oes-basket-actions (Clear + Submit)
       since the common action footer already carries both.
       Result message stays so post-submit feedback is still
       visible alongside the leg pills. -->
  {#if basketResultMsg}
    <div class="oes-basket-meta">
      <span class="oes-basket-result">{basketResultMsg}</span>
    </div>
  {/if}
</div>

<style>
  /* Basket bar — sticky bottom strip inside the modal when legs exist. */
  /* Per-account basket margin strip */
  .oes-basket-margin-strip {
    width: 100%;
    display: flex;
    flex-wrap: wrap;
    gap: 0.3rem 0.6rem;
    padding-bottom: 0.4rem;
    border-bottom: 1px solid var(--algo-green-18);
    margin-bottom: 0.2rem;
  }
  .bms-row {
    display: inline-flex;
    align-items: center;
    gap: 0.3rem;
    padding: 0.15rem 0.45rem;
    border-radius: 4px;
    font-size: var(--fs-sm);
    font-family: var(--font-numeric);
    border: 1px solid;
  }
  .bms-row-ok    { border-color: rgba(74,222,128,0.35); background: rgba(74,222,128,0.08); color: var(--c-long); }
  .bms-row-warn  { border-color: var(--algo-amber-35); background: var(--algo-amber-bg-soft); color: var(--c-action); }
  .bms-row-short { border-color: var(--algo-red-45); background: var(--c-short-10); color: var(--c-short); }
  .bms-row-err   { border-color: var(--algo-red-35); background: rgba(248,113,113,0.08); color: var(--c-short); }
  .bms-acct { font-weight: 700; margin-right: 0.15rem; }
  .bms-kv   { display: inline-flex; gap: 0.15rem; }
  .bms-k    { opacity: 0.65; }
  .bms-v    { font-variant-numeric: tabular-nums; }
  .bms-kv-short .bms-v { color: var(--c-short); }
  .bms-err  { opacity: 0.85; }

  .oes-basket-bar {
    position: sticky;
    bottom: 0;
    display: flex;
    align-items: center;
    flex-wrap: wrap;
    gap: 0.4rem 0.7rem;
    padding: 0.55rem 1rem;
    border-top: 2px solid var(--c-long);
    background: var(--algo-green-18);
    box-shadow: inset 0 4px 12px rgba(0,0,0,0.25);
    flex-shrink: 0;
    z-index: 2;
  }
  .oes-basket-result {
    font-family: monospace;
    font-size: var(--fs-sm);
    color: var(--algo-slate);
    margin-right: 0.4rem;
  }
  .oes-basket-meta {
    display: inline-flex;
    align-items: center;
    gap: 0.4rem;
    /* Alignment fix (2026-09-30) — this rule used to right-anchor the
       basket result message with an auto left margin, against this
       app's convention that elements flow left-aligned except the
       header / card-button-group. That rule is removed so the message
       flows inline after the pills instead. */
  }
  /* .oes-basket-actions retired with the Submit/Clear lift to the
     common footer (656be671). Audit defect #12. */

  /* Per-leg pills. Mirror the chain-tab basket palette so an
     operator scanning the bottom strip from any tab gets the same
     B / S colour, sym, lots stepper, and × remove affordance. */
  .oes-basket-pills {
    display: inline-flex;
    flex-wrap: wrap;
    gap: 0.3rem 0.35rem;
    align-items: center;
    flex: 1 1 auto;
    min-width: 0;
  }
  .oes-basket-pill {
    display: inline-flex;
    align-items: center;
    gap: 0.25rem;
    padding: 0.18rem 0.4rem;
    border-radius: 2px;
    border: 1px solid;
    font-family: monospace;
    font-size: var(--fs-xs);
    font-weight: 700;
    letter-spacing: 0.04em;
    line-height: 1;
    white-space: nowrap;
    /* Cap each pill at the basket-bar's inner width so a fully-loaded
       pill (sym + stepper + lots + qty + limit input + acct + wing
       chip + tmpl chip + remove) can't horizontally overflow the
       container on narrow viewports. min-width:0 lets internal flex
       children shrink. */
    max-width: 100%;
    min-width: 0;
    box-sizing: border-box;
  }
  /* Mobile (< 720 px) — flip the pill from a single nowrap row to a
     wrapping flex container so the limit input + acct select + wing
     + tmpl chips can drop to a second line instead of pushing past
     the modal's right edge. Operator: "the order chips overflowing
     the container horizontally on mobile." Each chip keeps its own
     fixed width; the pill grows vertically rather than horizontally. */
  @media (max-width: 720px) {
    .oes-basket-pill {
      flex-wrap: wrap;
      white-space: normal;
      row-gap: 0.2rem;
    }
    /* Tighten the inner inputs so two of them can sit side-by-side on
       narrow viewports without forcing a wrap on every chip. */
    .oes-basket-pill-limit { width: 3.2rem !important; }
    .oes-basket-pill-acct-wrap,
    .oes-basket-pill-acct-static { max-width: 4.5rem; }
    .oes-basket-pill-wing,
    .oes-basket-pill-tpl-chip { max-width: 6rem; overflow: hidden; text-overflow: ellipsis; }
  }
  .oes-basket-pill-buy {
    color:        var(--c-long);
    border-color: rgba(74,222,128,0.35);
    /* -22 (stronger tier), not the faint -14 rest-state alpha most
       other -14 consumers use — operator: "the order info card
       background the text is not very user friendly". -14 read as
       low-contrast against the dark modal background; -22 is this
       app's existing "needs more visual weight" tier (already used
       for hover/emphasis elsewhere, e.g. --close-btn-danger-bg-hover),
       reused here rather than inventing a new alpha value. */
    background:   var(--c-long-22);
  }
  .oes-basket-pill-sell {
    color:        var(--c-short);
    border-color: var(--algo-red-border);
    background:   var(--c-short-22);
  }
  .oes-basket-pill-side {
    font-weight: 900;
    padding-right: 0.18rem;
    border-right: 1px solid currentColor;
    opacity: 0.9;
  }
  .oes-basket-pill-sym {
    font-weight: 800;
    color: var(--algo-blue-tint);
  }
  .oes-basket-pill-sym :global(.leg-root)   { color: var(--algo-blue-tint); font-weight: 700; }
  .oes-basket-pill-sym :global(.leg-month)  { color: rgba(148,163,184,0.70); font-weight: 400; }
  .oes-basket-pill-sym :global(.leg-strike) { color: var(--algo-blue-tint); }
  .oes-basket-pill-sym :global(.leg-sep)    { opacity: 0.35; }
  /* Same amber-chip treatment as QtyInput.svelte's `.ot-lots-step`
     (the ticket form's own lot stepper) — reused, not reinvented, so
     the +/− read as one consistent "true button" affordance across
     both surfaces. Operator (2026-09-29): these were borderless/
     transparent at rest and didn't read as buttons in the basket
     pill row. Sized down from `.ot-lots-step`'s 2rem to fit the
     compact pill context. */
  .oes-basket-pill-step {
    width: 1.15rem;
    height: 1.15rem;
    display: inline-flex;
    align-items: center;
    justify-content: center;
    border-radius: 3px;
    border: 1px solid var(--algo-amber-45);
    background: var(--algo-amber-10);
    color: var(--c-action);
    font-weight: 800;
    font-family: monospace;
    line-height: 1;
    padding: 0;
    cursor: pointer;
    flex: 0 0 auto;
    box-sizing: border-box;
    touch-action: manipulation;
    -webkit-user-select: none;
    user-select: none;
  }
  .oes-basket-pill-step:hover:not(:disabled) {
    background: var(--c-action-22, var(--algo-amber-bg-strong));
    border-color: rgba(251, 191, 36, 0.75);
  }
  .oes-basket-pill-step:disabled { opacity: 0.35; cursor: not-allowed; }
  .oes-basket-pill-lots {
    min-width: 1rem;
    text-align: center;
    font-weight: 800;
    color: var(--algo-blue-tint);
  }
  .oes-basket-pill-qty {
    font-size: var(--fs-2xs);
    opacity: 0.7;
    font-weight: 600;
  }
  /* Per-leg account picker — wrapper around the custom <Select>
     component so the popup matches the platform's account-picker
     style everywhere. Sized narrow so two-leg pills don't blow up
     the basket bar's horizontal budget. */
  .oes-basket-pill-acct-wrap {
    margin-left: 0.35rem;
    max-width: 5.5rem;
    font-size: var(--fs-xs);
  }
  .oes-basket-pill-acct-wrap :global(.algo-select-btn) {
    height: 1.2rem;
    padding: 0 0.25rem;
    background: var(--white-06);
    color: var(--algo-slate);
    border: 1px solid rgba(125,211,252,0.32);
    border-radius: 2px;
    font-family: var(--font-numeric);
    font-size: var(--fs-xs);
  }
  .oes-basket-pill-acct-wrap :global(.algo-select-btn:hover) {
    border-color: rgba(125,211,252,0.65);
  }
  .oes-basket-pill-acct-static {
    margin-left: 0.35rem;
    color: var(--algo-sky);
    font-size: var(--fs-xs);
    font-family: var(--font-numeric);
    opacity: 0.85;
  }
  .oes-basket-pill-remove {
    border: none;
    background: transparent;
    color: rgba(255,255,255,0.55);
    font-weight: 900;
    font-family: monospace;
    cursor: pointer;
    padding: 0 0.2rem;
    margin-left: 0.1rem;
    line-height: 1;
  }
  .oes-basket-pill-remove:hover:not(:disabled) { color: var(--c-short); }
  .oes-basket-pill-remove:disabled { opacity: 0.35; cursor: not-allowed; }
  /* BRACKET per-leg chip / editor CSS removed entirely — T3.3,
     bracket-removal. */

  .oes-basket-pill.is-disabled { opacity: 0.55; }
  /* Focused pill — the basket leg `_chainMktExch` resolves the
     market-open badge against. Slate-blue outer ring so the operator
     can see at a glance "this pill is driving the badge". The whole
     pill is clickable to set focus; hovering shows the affordance via
     cursor: pointer + a faint ring. */
  .oes-basket-pill { cursor: pointer; transition: box-shadow 0.12s; }
  .oes-basket-pill:hover:not(.is-focused) {
    box-shadow: inset 0 0 0 1px rgba(165, 180, 252, 0.32);
  }
  .oes-basket-pill.is-focused {
    box-shadow: 0 0 0 1.5px rgba(165, 180, 252, 0.45);
  }
  .oes-basket-pill-limit-wrap {
    display: inline-flex;
    align-items: center;
    gap: 0.05rem;
    margin-left: 0.3rem;
  }
  .oes-basket-pill-limit-prefix {
    font-size: var(--fs-md);
    /* A3 (2026-09 audit) — stale rgba(200,216,240,α); alpha preserved. */
    color: color-mix(in srgb, var(--algo-slate) 60%, transparent);
    line-height: 1;
  }
  .oes-basket-pill-limit {
    width: 5em;
    background: rgba(15,25,45,0.7);
    border: 1px solid var(--algo-sky-border-soft);
    border-radius: 3px;
    color: var(--algo-slate);
    font-family: 'Roboto Mono', monospace;
    font-variant-numeric: tabular-nums;
    font-size: var(--fs-lg);
    padding: 0.1rem 0.25rem;
    text-align: right;
    -moz-appearance: textfield;
    appearance: textfield;
  }
  .oes-basket-pill-limit::-webkit-inner-spin-button,
  .oes-basket-pill-limit::-webkit-outer-spin-button { -webkit-appearance: none; appearance: none; }
  .oes-basket-pill-limit:focus {
    outline: none;
    border-color: rgba(125,211,252,0.7);
  }
  .oes-basket-pill-limit-warn {
    border-color: rgba(248,113,113,0.7);
    color: var(--c-short);
  }
  /* .oes-basket-clear / .oes-basket-submit retired with the
     duplicate-buttons drop (656be671); the common footer's
     .oes-common-clear / .oes-common-submit own those affordances
     now. Audit defect #12. */
</style>
