<script>
  // SymbolPanelFooter — common action footer (notice / margin chip / submit)
  // extracted verbatim from SymbolPanel.svelte (no behaviour change). All state,
  // the submit handler and the depth/disabled gate stay in SymbolPanel; this
  // component only renders them and calls back through `onSubmitClick`.
  import InfoHint from '$lib/InfoHint.svelte';
  import { aggFmt as aggFmtMargin } from '$lib/format';

  /** @type {{
   *   _activeTab: string,
   *   _modalSide: any,
   *   _modalNotice: any,
   *   _stickyResultMsg: string,
   *   _stickyResultLevel: string,
   *   basketLegs: any[],
   *   _basketMarginRows: any[],
   *   _marginInfo: any,
   *   _marginPillCls: string,
   *   _ticketState: any,
   *   _submitFlavor: string,
   *   _submitLabel: string,
   *   _ticketDepthPending: boolean,
   *   _basketDepthPending: boolean,
   *   _sharedDraftMode: boolean,
   *   basketSubmitting: boolean,
   *   _ticketOwnSubmitBusy: boolean,
   *   _isModifyTicket?: boolean,
   *   onCancelOrder?: () => void,
   *   disabled: boolean,
   *   onSubmitClick: () => void,
   * }} */
  let {
    _activeTab,
    _modalSide,
    _modalNotice,
    _stickyResultMsg,
    _stickyResultLevel,
    basketLegs,
    _basketMarginRows,
    _marginInfo,
    _marginPillCls,
    _ticketState,
    _submitFlavor,
    _submitLabel,
    _ticketDepthPending,
    _basketDepthPending,
    _sharedDraftMode,
    basketSubmitting,
    _ticketOwnSubmitBusy,
    _isModifyTicket = false,
    onCancelOrder = () => {},
    disabled,
    onSubmitClick,
  } = $props();
</script>

  <div class="oes-common-actions">
    <!-- Mode pill + chase controls + Clear lifted to the picker row
         (heading row) above. The dedicated mode/chase row that used
         to sit here was removed per operator request — its space
         merged with the picker row so the modal/page footprint is
         tighter. -->

    <!-- Single action row, three-priority left slot:
           1. Notice (market closed / broker disconnected / preview
              error) — wins over everything.
           2. Cash info — when the order consumes cash (equity buy/
              sell, long option premium).
           3. Margin info — for SPAN-collateralised orders (short
              options, futures).
         Then the button cluster sits on the right. -->
    <div class="oes-common-row">
      {#if _stickyResultMsg}
        <span class="oes-sticky-result oes-sticky-result-{_stickyResultLevel || 'ok'}"
              title={_stickyResultMsg}>
          {_stickyResultMsg}
        </span>
      {:else if _modalNotice}
        <span class="oes-notice oes-notice-{_modalNotice.level}"
              title={_modalNotice.detail || _modalNotice.text}>
          {_modalNotice.text}
        </span>
      {:else if (_activeTab === 'ticket' && !_modalSide) || (_activeTab === 'chain' && basketLegs.length === 0)}
        <!-- Operator: "the message Place an order — pick BUY or SELL
             above should also be displayed after cold start in chain
             to keep it in sync with ticket. the message should be
             displayed like a chip both the tabs. and should get
             updates later for margin, cash related info."
             Both tabs render a chip-styled cold prompt during their
             own idle state — Ticket = no side picked, Chain = no
             basket legs staged. The same slot later gets the
             margin/cash chip the moment the operator picks a side
             (Ticket) or stages a leg (Chain). -->
        <span class="oes-cold-prompt"
              title={_activeTab === 'chain'
                ? 'Click +CE / +PE on a strike row to stage a basket leg'
                : 'Pick a side (BUY / SELL) in the form above to enable Submit'}>
          {_activeTab === 'chain'
            ? 'Place an order — pick a strike from the chain'
            : 'Place an order — pick BUY or SELL above'}
        </span>
      {:else if _marginInfo && !(_activeTab === 'chain' && _basketMarginRows.length > 0)}
        <!-- Margin pill is shared between Chain and Ticket so
             the operator reads the same Required / Avail values
             regardless of which tab is active. Operator:
             "margin message should be common between chain and
             order ticket". The chain-basket aggregate pill on
             the basket-pill row above stays as a per-leg
             breakdown; this is the single live preview.
             Audit fix — on Chain tab with staged legs, the chip's
             value reflects the Ticket form's stale last-entered
             state (qty / side / price). Hide it then so the
             basket-aggregate rows rendered above the basket bar
             are the operator's single source of truth. -->

        <!-- cashFlowKind (2026-11 real-money audit fix; duplicated-
             logic audit follow-up) — one of 'cash_cost' |
             'margin_required' | 'cash_released' | 'margin_released'.
             `_marginInfo.cashFlowKind` is now ALWAYS populated
             upstream (both the loading and resolved branches of the
             `_marginInfo` derived resolve it via the canonical
             `resolveChipCashFlowKind`/`marginChipMode` classifier —
             see that derived's own comments) — the old crude
             `isCashMode ? 'cash_cost' : 'margin_required'` fallback
             here was a SECOND, duplicate guess that could disagree
             with it and is no longer reachable. -->
        {@const _cfKind = _marginInfo.cashFlowKind}
        {@const _isCash = _cfKind === 'cash_cost' || _cfKind === 'cash_released'}
        {@const _reqNeg = !!_marginInfo.requiredNegative}
        {@const _estCredit = _marginInfo.estCredit}
        <!-- Post-review correctness fix: a close order's broker
             `required` figure is near-zero (closing commits no NEW
             cash/margin) — it is NEVER the amount actually released.
             Showing "Cash released: ₹0.00" or "Margin released:
             ₹15,000" (a positive, possibly Dhan/Groww-inflated
             requirement) under a "released" label asserts a false
             amount. Only a genuinely negative `required` (a real
             broker-reported credit) gets the literal 'Released ₹|x|'
             treatment. For cash_released, `_estCredit` (this order's
             own price × qty — the real premium coming back) stands
             in for the broker's meaningless near-zero figure; with
             no limit price yet, show no number at all rather than
             guess one. For margin_released, there is no equivalent
             simple estimate, so the pill keeps the HONEST 'Req ₹X'
             figure and the tooltip states the direction without
             calling that number a release amount. -->
        {@const _noCreditYet = _cfKind === 'cash_released' && !_reqNeg && _estCredit == null}
        {@const _reqKey = _reqNeg ? 'Released'
          : (_cfKind === 'cash_released' && _estCredit != null) ? 'Credit'
          : _isCash ? 'Cost' : 'Req'}
        {@const _avlKey = _isCash ? 'Cash' : 'Avail'}
        {@const _reqDisplayVal = _reqNeg ? Math.abs(_marginInfo.required)
          : (_cfKind === 'cash_released' && _estCredit != null) ? _estCredit
          : _marginInfo.required}
        {@const _computingWord = _cfKind === 'cash_cost' ? 'cost'
          : _cfKind === 'cash_released'   ? 'cash release'
          : _cfKind === 'margin_released' ? 'margin release'
          : 'margin'}
        <!-- Tooltip text is built explicitly per case rather than one
             generic template — the margin_released and no-estimate
             cash_released cases must not pair a "released" verb with
             a number that isn't actually the release amount. -->
        {@const _tooltipText = _marginInfo.error
          ? `Preview: ${_marginInfo.error}`
          : _marginInfo.loading
            ? `Computing ${_computingWord}…`
            : _reqNeg
              ? `${_isCash ? 'Cash released' : 'Margin released'}: ₹${aggFmtMargin(Math.abs(_marginInfo.required))} vs ${_avlKey} ₹${aggFmtMargin(_marginInfo.available ?? 0)}`
              : _cfKind === 'cash_released' && _estCredit != null
                ? `Cash released (est. premium): ₹${aggFmtMargin(_estCredit)} vs ${_avlKey} ₹${aggFmtMargin(_marginInfo.available ?? 0)}`
                : _cfKind === 'cash_released'
                  ? `Closing releases cash — set a limit price for an estimate vs ${_avlKey} ₹${aggFmtMargin(_marginInfo.available ?? 0)}`
                  : _cfKind === 'margin_released'
                    ? `Closing a short releases margin — broker req ₹${aggFmtMargin(_marginInfo.required)} vs ${_avlKey} ₹${aggFmtMargin(_marginInfo.available ?? 0)}`
                    : `${_cfKind === 'cash_cost' ? 'Cash debit' : 'Margin required'}: ₹${aggFmtMargin(_reqDisplayVal)} vs ${_avlKey} ₹${aggFmtMargin(_marginInfo.available ?? 0)}`}
        <!-- Operator: "for the margin area allocate to two rows
             of space". Required + Available stack on two lines
             (kept inline-grid for tight alignment). Buttons
             below match the new pill height. -->
        <span class="oes-margin-pill oes-margin-pill-{_marginPillCls} oes-margin-pill-stack"
              title={_tooltipText}>
          {#if _marginInfo.error}
            ⚠ {_marginInfo.error}
          {:else if _marginInfo.loading}
            Computing {_computingWord}…
          {:else if _noCreditYet}
            <span class="oes-margin-pill-row">Releases cash</span>
            {#if _marginInfo.available != null}
              <span class="oes-margin-pill-sep">·</span>
              <span class="oes-margin-pill-row">
                <span class="oes-margin-pill-key">{_avlKey}</span>
                <span class="oes-margin-pill-val">{aggFmtMargin(_marginInfo.available)}</span>
              </span>
            {/if}
          {:else}
            <span class="oes-margin-pill-row">
              <span class="oes-margin-pill-key">{_reqKey}</span>
              <span class="oes-margin-pill-val">{aggFmtMargin(_reqDisplayVal)}</span>
            </span>
            {#if _marginInfo.available != null}
              <span class="oes-margin-pill-sep">·</span>
              <span class="oes-margin-pill-row">
                <span class="oes-margin-pill-key">{_avlKey}</span>
                <span class="oes-margin-pill-val">{aggFmtMargin(_marginInfo.available)}</span>
              </span>
            {/if}
          {/if}
        </span>
        {#if _marginInfo.closeExemptionNote}
          <!-- Bug 3 "show both" fix (operator-confirmed) — Dhan/Groww
               price a verified close independently of the account's
               existing book, so the figure above may be overstated.
               Shown ONLY when the backend sets this note (Dhan/Groww
               verified close); never for Kite, which already nets. -->
          <InfoHint popup text={_marginInfo.closeExemptionNote} />
        {/if}
      {/if}
      <!-- Ticket-only side preview label REMOVED (2026-09-29, operator:
           "remove the text before order submit in order ticket") —
           it duplicated what the Submit button's own label already
           says (e.g. "Submit · CLOSE/BUY 90"). Side is still set via
           the ticket body's own SideToggle (BUY/SELL pills, always
           rendered regardless of actionsHidden — see OrderTicket.svelte's
           ot-row-knobs); nothing functional was lost, only the
           redundant preview text. -->
      {#if _activeTab === 'ticket' && basketLegs.length === 0 && _ticketState.summary}
        <span class="oes-submit-summary" data-testid="submit-summary"
              title="Exactly what Submit will place">{_ticketState.summary}</span>
      {/if}
      {#if _isModifyTicket}
        <!-- Modify mode: Cancel Order cancels the working order with the broker
             (OrderTicket owns the one cancel path; this only bumps its trigger). -->
        <button type="button" class="oes-common-cancel-order"
          data-testid="cancel-order"
          disabled={_ticketState.submitting}
          title="Cancel this working order with the broker"
          onclick={onCancelOrder}>{_ticketState.submitting ? '…' : 'Cancel Order'}</button>
      {/if}
      <button type="button" class="oes-common-submit"
        class:oes-common-submit-buy={_submitFlavor === 'buy'}
        class:oes-common-submit-sell={_submitFlavor === 'sell'}
        class:oes-common-submit-basket={basketLegs.length > 0 || _submitFlavor === 'basket'}
        class:oes-common-submit-narrow={basketLegs.length > 0}
        class:oes-common-submit-depth-pending={_ticketDepthPending || _basketDepthPending}
        class:oes-common-submit-draft={_sharedDraftMode}
        class:draft-d-prefix={_sharedDraftMode && !_isModifyTicket}
        title={basketLegs.length > 0
          ? (_basketDepthPending ? 'Waiting for market depth (bid/ask) for a leg' : (_sharedDraftMode ? 'Add legs to payoff chart (no broker order)' : 'Submit'))
          : (_activeTab === 'chain'
              ? 'Add legs via +CE / +PE on the chain rows first'
              : _ticketOwnSubmitBusy
                ? (_ticketState.pending ? 'Still processing — check Orders' : 'Placing…')
                : _ticketDepthPending
                  ? 'Waiting for market depth (bid/ask) for this strike'
                  : 'Place the order')}
        {disabled}
        onclick={onSubmitClick}>{basketSubmitting
            ? 'Placing…'
            : (basketLegs.length > 0
                ? _submitLabel
                : _ticketOwnSubmitBusy
                  ? (_ticketState.pending ? 'Processing…' : 'Placing…')
                  : _submitLabel)}</button>
    </div>
  </div>

<style>
  /* ── Common action footer (modal-mode only) ─────────────────────── */
  /* Two-row stack: buttons on top, margin row below. */
  .oes-common-actions {
    display: flex;
    flex-direction: column;
    align-items: stretch;
    gap: 0.3rem;
    padding: 0.5rem 0.4rem;
    background: rgba(15, 23, 42, 0.55);
    border-top: 1px solid var(--algo-amber-bg-hover);
    flex-shrink: 0;
  }
  .oes-common-row {
    /* Shared control-height / control-value-font tokens (order-ticket
       visual-consistency pass) — mirrors the same declaration on
       OrderTicket.svelte's .ot-modal. Scoped to THIS row, not the
       whole .oes-modal — the row is the only place these tokens are
       meant to apply (side selector / submit / basket icon / margin
       chip below). Declaring it any higher (e.g. on .oes-modal itself)
       would also resize every OTHER Select in the shell that has
       nothing to do with this fix: the header account/exchange
       pickers, the Chain-tab controls, and the per-leg account Select
       inside basket pills — all out of this pass's scope. */
    --ctl-h: 1.7rem;
    --ctl-fs: var(--fs-md);
    display: flex;
    align-items: center;
    /* Buttons stay pinned right on the same row as the margin chip /
       message; with no chip (e.g. draft) they still sit at the right edge. */
    justify-content: flex-end;
    gap: 0.45rem;
  }

  .oes-common-spacer { flex: 1 1 0; }

  /* Operator naming convention: the left-slot chip is the "margin
     chip" (regardless of whether it's showing margin / cash / notice /
     sticky / cold prompt). All four variants share these layout rules:
       · flex-grow to fill available width (button widths stay fixed)
       · height pinned to 1.7rem so the chip and every action button
         in the row read as a single horizontal stripe
     Audit fix history — selector previously used `> *:first-child`
     which accidentally matched the basket icon on an empty info slot
     and let it expand to ~300px, intercepting clicks on Submit +
     BUY/SELL. Named-class selector below targets ONLY the info-slot
     elements so the action cluster keeps its natural sizing. */
  .oes-common-row > .oes-sticky-result,
  .oes-common-row > .oes-notice,
  .oes-common-row > .oes-cold-prompt,
  .oes-common-row > .oes-margin-pill {
    flex: 1 1 auto;
    min-width: 0;
    min-height: var(--ctl-h, 1.7rem);
    box-sizing: border-box;
    display: inline-flex;
    align-items: center;
  }
  /* Cold-start prompt — same chip styling as the margin pill so both
     tabs read consistently during cold start. Operator: "the message
     should be displayed like a chip both the tabs." Faint slate fill
     + subtle border so it reads as a hint, not a real notice. The
     same slot later carries the margin/cash chip the moment the
     operator picks a side (Ticket) or stages a basket leg (Chain). */
  .oes-cold-prompt {
    display: inline-flex;
    align-items: center;
    height: var(--ctl-h, 1.7rem);
    padding: 0 0.7rem;
    border-radius: 3px;
    border: 1px solid color-mix(in srgb, var(--text-med) 22%, transparent);
    background: rgba(15, 25, 45, 0.45);
    font-family: var(--font-numeric);
    font-size: var(--fs-sm);
    color: var(--text-lo);
    font-style: italic;
    letter-spacing: 0.02em;
    box-sizing: border-box;
    white-space: nowrap;
    overflow: hidden;
    text-overflow: ellipsis;
  }

  /* Inline notice — error / warning / info banner that sits in the
     action row's left slot. Replaces the cash/margin chip when active
     so the operator sees the blocker BEFORE they click submit. Tinted
     by level (err = red, warn = amber, info = sky) — same palette as
     the .oes-margin-pill variants for visual consistency. */
  .oes-notice {
    display: inline-flex;
    align-items: center;
    padding: 0.3rem 0.6rem;
    border-radius: 3px;
    font-family: var(--font-numeric);
    font-size: var(--fs-sm);
    font-weight: 700;
    border: 1px solid transparent;
    white-space: nowrap;
    max-width: 100%;
    overflow: hidden;
    text-overflow: ellipsis;
  }
  .oes-notice-err  { background: var(--algo-red-18); border-color: var(--algo-red-border); color: var(--c-short); }
  .oes-notice-warn { background: rgba(251,191,36,0.16); border-color: var(--algo-amber-50); color: var(--c-action); }
  .oes-notice-info { background: rgba(56,189,248,0.16); border-color: rgba(56,189,248,0.50); color: #38bdf8; }

  /* Sticky result line — same shape as notice; replaces the
     transient basketResultMsg that vanished alongside the basket
     bar after a successful chase placement. Lives in the
     common-actions LEFT slot for ~3 s after submit lands. */
  .oes-sticky-result {
    display: inline-flex;
    align-items: center;
    padding: 0.3rem 0.6rem;
    border-radius: 3px;
    font-family: var(--font-numeric);
    font-size: var(--fs-sm);
    font-weight: 700;
    border: 1px solid transparent;
    white-space: nowrap;
    max-width: 100%;
    overflow: hidden;
    text-overflow: ellipsis;
  }
  .oes-sticky-result-ok {
    background: var(--algo-green-18);
    border-color: var(--algo-green-border);
    color: var(--c-long);
  }
  /* Audit fix — basket partial-failure warn level. Amber palette so
     the operator sees "some succeeded, some failed" as distinct from
     full-success (green) and full-failure (red). */
  .oes-sticky-result-warn {
    background: var(--algo-amber-bg-hover);
    border-color: var(--algo-amber-border);
    color: var(--c-action);
  }
  .oes-sticky-result-err {
    background: var(--algo-red-18);
    border-color: var(--algo-red-border);
    color: var(--c-short);
  }

  /* Margin pill — single chip showing "Req ₹X · Avail ₹Y" tinted by
     availability. ok = green, warn = amber, err = red, neutral = slate
     (loading / unknown). Anchored to the LEFT of the action button
     cluster so the operator scans amount → buttons → submit. */
  .oes-margin-pill {
    display: inline-flex;
    align-items: baseline;
    gap: 0.35rem;
    padding: 0.3rem 0.6rem;
    border-radius: 3px;
    font-family: var(--font-numeric);
    font-size: var(--fs-sm);
    font-weight: 600;
    border: 1px solid transparent;
    background: var(--slate-10);
    color: var(--algo-slate);
    white-space: nowrap;
    /* Alignment fix (2026-09-30) — at 320px width the Req/Avail text had
       no truncation, so it could paint over the Side/Submit buttons in
       the same row. `min-width: 0` is required alongside `overflow:
       hidden` because flex items default to `min-width: auto`, which
       would otherwise keep the pill at its content width regardless of
       the ellipsis rule (`.oes-common-row > .oes-margin-pill` already
       sets `min-width: 0` for that specific context; set it here too so
       the base class is safe in any flex context). */
    min-width: 0;
    overflow: hidden;
    text-overflow: ellipsis;
  }
  /* Single-row variant — Req and Avail sit side by side, separated by
     a middot (operator: "the margin area can be shown in a single
     row ... instead of current two rows" — was previously stacked
     two-high, see the archived rationale this replaces). Pinned to
     the shared --ctl-h (item 9) so it never resizes the footer row
     relative to its siblings. */
  .oes-margin-pill-stack {
    display: inline-flex;
    flex-direction: row;
    align-items: baseline;
    justify-content: center;
    gap: 0.4rem;
    padding: 0.15rem 0.6rem;
    line-height: 1.05;
    height: var(--ctl-h, 1.7rem);
    min-height: var(--ctl-h, 1.7rem);
    box-sizing: border-box;
    min-width: 0;
    overflow: hidden;
  }
  .oes-margin-pill-row {
    display: inline-flex;
    align-items: baseline;
    gap: 0.3rem;
    flex-shrink: 1;
    /* Alignment fix (2026-09-30) — paired with the parent
       `.oes-margin-pill`'s overflow:hidden so an overlong Req/Avail
       value inside this row is clipped, not painted past the pill's
       own edge. */
    min-width: 0;
    overflow: hidden;
  }
  .oes-margin-pill-key {
    text-transform: uppercase;
    font-weight: 700;
    letter-spacing: 0.05em;
    opacity: 0.75;
  }
  .oes-margin-pill-val {
    font-variant-numeric: tabular-nums;
    font-weight: 700;
  }
  .oes-margin-pill-sep {
    opacity: 0.5;
  }
  .oes-margin-pill-ok {
    background: var(--algo-green-bg-mid);
    border-color: var(--algo-green-45);
    /* Token consolidation (item 11) — was a hardcoded #86efac literal;
       the established "long/ok" token elsewhere in the app is
       var(--c-long) (#4ade80). */
    color: var(--c-long);
  }
  .oes-margin-pill-warn {
    background: rgba(251, 191, 36, 0.16);
    border-color: var(--algo-amber-50);
    color: var(--c-action);
  }
  .oes-margin-pill-err {
    background: var(--algo-red-18);
    border-color: var(--algo-red-border);
    color: var(--c-short);
  }
  .oes-margin-pill-neutral {
    background: rgba(126, 151, 184, 0.12);
    border-color: rgba(126, 151, 184, 0.35);
    color: var(--algo-slate);
  }

  .oes-common-basket,
  .oes-common-side,
  .oes-submit-summary {
    font-size: var(--fs-lg); font-variant-numeric: tabular-nums;
    color: var(--algo-muted);
    white-space: nowrap; overflow: hidden; text-overflow: ellipsis;
    max-width: 100%; align-self: center;
  }
  /* Cancel Order (modify mode) — red outline secondary, same family as
     .ot-btn-cancel-order in TicketFooterActions. */
  .oes-common-cancel-order {
    height: var(--ctl-h, 1.7rem);
    padding: 0 0.85rem;
    border-radius: 3px;
    font-family: var(--font-numeric);
    font-size: var(--fs-md);
    font-weight: 700;
    cursor: pointer;
    flex-shrink: 0;
    border: 1px solid var(--btn-sell-border);
    background: transparent;
    color: var(--c-short);
  }
  .oes-common-cancel-order:hover:not(:disabled) { background: var(--btn-sell-bg-hi); }
  .oes-common-cancel-order:disabled { opacity: 0.45; cursor: not-allowed; }
  .oes-common-submit {
    /* Operator: "all buttons should be of same height." Submit + side
       single button + basket icon all pinned to the shared --ctl-h. */
    height: var(--ctl-h, 1.7rem);
    padding: 0 0.85rem;
    border-radius: 3px;
    font-family: var(--font-numeric);
    font-size: var(--fs-md);
    font-weight: 700;
    letter-spacing: 0.04em;
    cursor: pointer;
    background: transparent;
    border: 1px solid rgba(125, 211, 252, 0.45);
    color: var(--algo-sky);
    transition: background 0.12s, border-color 0.12s, color 0.12s;
  }
  /* Compact Submit label when basket is active — short "Submit (N)"
     text + slightly smaller font + tighter padding so the cluster
     fits even on narrow viewports. */
  .oes-common-submit-narrow {
    font-size: var(--fs-sm);
    padding-left: 0.55rem;
    padding-right: 0.55rem;
    letter-spacing: 0.02em;
  }

  .oes-common-basket:hover:not(.is-disabled) { background: var(--algo-sky-bg); }
  /* Grayed-out +Basket on Chain tab — affordance stays visible so
     the operator knows the basket flow exists; clicking it would
     do nothing on Chain (per-row +CE / +PE is the path there). */
  .oes-common-basket.is-disabled {
    cursor: not-allowed;
    opacity: 0.45;
  }
  .oes-common-side-buy  { border-color: var(--algo-green-border); color: var(--c-long); }
  .oes-common-side-sell { border-color: var(--algo-red-border); color: var(--c-short); }
  .oes-common-side-buy:hover  { background: rgba(74, 222, 128, 0.12); }
  .oes-common-side-sell:hover { background: var(--algo-red-12); }
  .oes-common-submit-buy {
    background: var(--algo-green-18);
    border-color: rgba(74, 222, 128, 0.65);
    color: var(--c-long);
  }
  .oes-common-submit-sell {
    background: var(--algo-red-18);
    border-color: rgba(248, 113, 113, 0.65);
    color: var(--c-short);
  }
  .oes-common-submit-buy:hover  { background: rgba(74, 222, 128, 0.28); }
  .oes-common-submit-sell:hover { background: rgba(248, 113, 113, 0.28); }
  /* Basket submit — sky to signal "multiple legs at once", distinct
     from the directional buy/sell palette. --c-info itself is left
     untouched — it's the app-wide "interactive affordance" token,
     out of this pass's scope. */
  .oes-common-submit-basket {
    background: rgba(125, 211, 252, 0.18);
    border-color: rgba(125, 211, 252, 0.65);
    color: var(--algo-sky);
  }
  .oes-common-submit-basket:hover { background: rgba(125, 211, 252, 0.28); }
  /* Draft mode keeps the normal buy / sell / basket colour coding (green,
     red, sky); only the circled-D prefix (.draft-d-prefix, app.css) marks
     it as "no broker order". Keyed on `_sharedDraftMode`, the identical flag
     the real no-broker-call behaviour is gated on, so the D can never show
     while a live order is about to be placed. */
  /* Depth-pending — LIMIT/SL ticket path OR any basket leg still
     waiting on a live chain quote (mirrors OrderTicket's own
     .ot-submit-depth-pending; GTT exit legs never reach this button).
     Overrides buy/sell/basket colour with the same neutral slate used
     elsewhere for "placeholder, not real yet" state. */
  .oes-common-submit.oes-common-submit-depth-pending {
    background: rgba(148, 163, 184, 0.14);
    border-color: rgba(148, 163, 184, 0.45);
    color: var(--c-muted);
  }
</style>
