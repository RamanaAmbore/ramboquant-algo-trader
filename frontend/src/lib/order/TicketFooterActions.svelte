<script>
  /**
   * Footer action row (Clear / + Basket / Submit variants / Cancel Order).
   * Presentational: every state value comes in as a prop, every click goes out
   * through a callback owned by OrderTicket.svelte (submit, addToBasket,
   * clearForm, onCancelOrder).
   */
  let {
    submitOk, submitPending, clearForm, onAddToBasket, action, validationErr,
    submitting, noSymbol: _noSymbol, addToBasket, basketMode, orderId,
    onCancelOrder, isDemo: _isDemo, depthPending: _depthPending, draftMode,
    side: _side, mode: _mode, sideLabels, submit,
  } = $props();
</script>

<div class="ot-footer-actions">
        {#if submitOk || submitPending}
          <!-- Post-submit success (or an indeterminate timeout — D3):
               Clear wipes the form so the operator can immediately enter
               the next order (operator: "there is not exit button
               required. probably clear button required"). × on the
               SymbolPanel header handles modal dismissal. No Submit here
               while pending — the operator must confirm via the order
               book before firing anything else for this ticket. -->
          <button type="button" class="ot-exit"
                  title="Reset the ticket to a clean form"
                  onclick={clearForm}>Clear</button>
        {:else}
          <button type="button" class="ot-exit"
                  title="Reset the ticket to a clean form"
                  onclick={clearForm}>Clear</button>
          {#if onAddToBasket && action === 'open'}
            <button type="button" class="ot-basket"
                    disabled={!!validationErr || submitting || _noSymbol}
                    title="Add this leg to the basket — place every leg together later"
                    onclick={addToBasket}>+ Basket</button>
          {/if}
          {#if basketMode && action === 'open'}
            <button type="button" class="ot-submit ot-submit-basket-mode"
                    disabled={!!validationErr || _noSymbol}
                    onclick={addToBasket}>
              + Add to basket
            </button>
          {:else}
            {#if action === 'modify' && orderId}
              <!-- Cancel Order — red secondary button shown only in modify
                   mode. Calls DELETE /api/orders/{id} then notifies the
                   caller (loadOrders) and closes the modal. Uses the same
                   `submitting` lock as the Modify submit so both buttons
                   disable together while the request is in flight. -->
              <button type="button" class="ot-btn-cancel-order"
                      disabled={submitting}
                      title="Cancel this working order with the broker"
                      onclick={onCancelOrder}>
                {submitting ? '…' : 'Cancel Order'}
              </button>
            {/if}
            <!-- Direct-submit button. Operator: "I tried closing position
                 using the order, it didn't place the order" — the
                 unified-basket spec retired this for action='open' (the
                 basket path replaces it), but action='close' /
                 action='modify' / action='repeat' flows still need a
                 standalone Submit because basket isn't the right vehicle
                 for those. Label varies by action so the operator knows
                 what's about to fire. -->
            <button type="button" class="ot-submit"
                    class:ot-submit-buy={_side === 'BUY' && !draftMode && !(!_isDemo && _depthPending)}
                    class:ot-submit-sell={_side === 'SELL' && !draftMode && !(!_isDemo && _depthPending)}
                    class:ot-submit-draft={draftMode}
                    class:ot-submit-demo={_isDemo}
                    class:ot-submit-depth-pending={!_isDemo && !draftMode && _depthPending}
                    disabled={_isDemo ? false : (!!validationErr || submitting || _noSymbol || (!draftMode && _depthPending))}
                    title={_isDemo ? 'Demo mode — click to learn how to enable real orders' : (_mode === 'halt' ? 'Live trading halted' : (draftMode ? 'Add leg to payoff chart (no broker order)' : (_depthPending ? 'Waiting for market depth (bid/ask) for this strike' : '')))}
                    onclick={submit}>
              {#if _isDemo}Submit (Demo){:else if submitting}…
              {:else if draftMode}Add to Payoff
              {:else if action === 'modify'}Modify Order{orderId ? ' · #' + orderId : ''}
              {:else if action === 'close'}Close · {_side.toLowerCase()}
              {:else if action === 'repeat'}Place again
              {:else if sideLabels[_side]?.startsWith('CLOSE')}Close · {_side.toLowerCase()}
              {:else}Add · {_side.toLowerCase()}{/if}
            </button>
          {/if}
        {/if}
</div>

<style>
  .ot-footer-actions {
    display: flex;
    gap: 0.5rem;
    align-items: center;
    justify-content: flex-start;
  }
  .ot-exit,
  .ot-basket,
  .ot-submit {
    padding: 0.45rem 1rem;
    border-radius: 3px;
    font-size: var(--fs-lg);
    font-weight: 700;
    cursor: pointer;
    border: 1px solid transparent;
    flex-shrink: 0;
  }
  /* Exit — replaces Cancel + Submit after a successful order, and also
     stands in for Cancel before submit. Outlined champagne — reads as
     "close when ready", not as another primary action. */
  .ot-exit {
    background: rgba(212,146,12,0.12);
    border-color: rgba(212,146,12,0.55);
    color: #d4920c;
  }
  .ot-exit:hover { background: rgba(212,146,12,0.22); border-color: rgba(212,146,12,0.85); }
  /* Stage-into-basket — outlined amber, distinct from the filled
     green/red Submit. Reads as a secondary action: the operator
     can stack legs before placing the whole basket together. */
  .ot-basket {
    background: var(--algo-amber-10);
    border-color: var(--algo-amber-border);
    color: var(--c-action);
  }
  .ot-basket:hover:not(:disabled) {
    background: var(--algo-amber-20);
    border-color: var(--algo-amber-85);
  }
  .ot-basket:disabled { opacity: 0.45; cursor: not-allowed; }
  .ot-submit {
    background: var(--c-action);
    color: var(--navy-ink);
  }
  .ot-submit-buy  { background: var(--c-long); }
  .ot-submit-sell { background: var(--c-short); }
  /* Depth-pending — LIMIT/SL only (GTT exit legs never reach this button;
     they're placed server-side via the template's one-time acceptance
     check, not this ticket's depth poll). Overrides the buy/sell colour
     with the same neutral slate used elsewhere for "placeholder, not
     real yet" state (see app.css row-account-stale) so the operator reads
     "waiting", not "ready to submit but just dimmed". */
  .ot-submit.ot-submit-depth-pending {
    background: rgba(148, 163, 184, 0.18);
    color: var(--c-muted);
  }
  /* Demo variant — amber to match the Hire Me / Tour CTAs. Reads as
     "this is informational, not a money-mover". Tooltip + click → modal
     fires regardless of which side the operator picked, so we override
     the green/red side variants for demo. */
  .ot-submit.ot-submit-demo {
    background: var(--algo-amber-20);
    border: 1px solid var(--algo-amber-65);
    color: var(--c-action);
  }
  .ot-submit.ot-submit-demo:hover {
    background: var(--algo-amber-35);
    border-color: var(--algo-amber-90);
    color: #fcd34d;
  }
  /* Basket-mode primary action — amber outlined, distinct from the
     green/red fill so the operator reads "stage, don't fire yet". */
  .ot-submit-basket-mode {
    background: rgba(74,222,128,0.12);
    color: var(--c-long);
    border: 1px solid var(--algo-green-border);
  }
  .ot-submit-basket-mode:hover:not(:disabled) {
    background: var(--c-long-22);
    border-color: rgba(74,222,128,0.85);
  }
  .ot-submit:disabled { opacity: 0.45; cursor: not-allowed; }
  /* Cancel Order — red danger secondary, shown only in modify mode to the
     left of the Modify Order submit. Unified to the shared --btn-sell-*
     family (2026-10 P1 audit fix), matching HeldOrdersCard's .held-cancel
     + ChaseCard's .cc-kill + LogPanel's .lp-oc-cancel: border + resting
     color from the token, transparent at rest, hover swaps only the
     background. Was a hand-rolled rgba(248,113,113,…) recipe. */
  .ot-btn-cancel-order {
    padding: 0.45rem 1rem;
    border-radius: 3px;
    font-size: var(--fs-lg);
    font-weight: 700;
    cursor: pointer;
    flex-shrink: 0;
    border: 1px solid var(--btn-sell-border);
    background: transparent;
    color: var(--c-short);
  }
  .ot-btn-cancel-order:hover:not(:disabled) { background: var(--btn-sell-bg-hi); }
  .ot-btn-cancel-order:disabled { opacity: 0.45; cursor: not-allowed; }
  /* .ot-draft-toggle/.ot-draft-label removed 2026-10-21 (shared-row
     re-wire) — duplicated unchanged in SymbolPanel.svelte, which now
     renders the DRAFT checkbox for both tabs. The submit button's own
     .ot-submit-draft styling below is UNRELATED to the toggle markup
     (it's keyed off the bound `draftMode` prop, not any local toggle)
     and stays — OrderTicket's own footer submit button still needs it. */
  .ot-submit.ot-submit-draft {
    background: var(--algo-violet-bg-strong);
    border-color: var(--algo-violet-border);
    color: var(--algo-violet);
  }
  .ot-submit.ot-submit-draft:hover:not(:disabled) {
    background: rgba(192,132,252,0.35);
    border-color: rgba(192,132,252,0.80);
    color: #e9d5ff;
  }
  .ot-submit-basket-mode:disabled { opacity: 0.45; cursor: not-allowed; }
</style>
