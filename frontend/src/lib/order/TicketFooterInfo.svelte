<script>
  /** Post-submit success / indeterminate-pending strip under the footer actions. */
  let { submitOk, draftOk: _draftOk, submitPending } = $props();
</script>

{#if submitOk || _draftOk || submitPending}
  <div class="ot-footer-info">
    {#if submitPending}
      <div class="ot-pending">⏳ {submitPending}</div>
    {:else}
      <div class="ot-ok">✓ {_draftOk || submitOk}</div>
    {/if}
  </div>
{/if}

<style>
  /* Placed-order summary line — lives inside .ot-footer-info, to the
     left of the Exit button. Compact (no vertical margin, smaller pad
     than the prior block-level version) so the footer doesn't shove
     the form fields off-screen.
     min-width: 0 + max-width: 100% (2026-09-30, mobile overflow audit)
     — defensive backstop for the classic flexbox trap: a flex item's
     default `min-width: auto` can refuse to shrink below its content's
     min-content width even with `word-break: break-word` set, which
     would let a long placement message (e.g. a long option symbol +
     order id) push wider than `.ot-footer-info` and bleed past
     `.ot-modal`'s edge on mobile. Verified live at 412px with an
     unbroken 90-char token forced into the message (well beyond any
     real order id) — current Chromium already respects word-break in
     its automatic-minimum-size calculation here, so this doesn't
     change today's rendered layout, but it's a correct-by-construction
     guard against future browser/content changes, not a redundant no-op.
     box-sizing: border-box keeps max-width: 100% from re-adding the
     padding + border on top of the constrained width. */
  .ot-ok {
    background: var(--c-long-10);
    border: 1px solid var(--algo-green-45);
    color: var(--c-long);
    padding: 0.3rem 0.5rem;
    border-radius: 3px;
    font-size: var(--fs-md);
    font-weight: 700;
    line-height: 1.3;
    word-break: break-word;
    min-width: 0;
    max-width: 100%;
    box-sizing: border-box;
  }
  /* D3 — indeterminate submit-timeout state. Amber (action color),
     distinct from the green .ot-ok success so an operator scanning the
     footer can't mistake "still processing" for a confirmed fill.
     min-width/max-width/box-sizing — same mobile-overflow backstop as
     .ot-ok above (2026-09-30); see that rule's comment for rationale. */
  .ot-pending {
    background: var(--c-action-14, var(--algo-amber-bg));
    border: 1px solid var(--algo-amber-45);
    color: var(--algo-amber, var(--c-action));
    padding: 0.3rem 0.5rem;
    border-radius: 3px;
    font-size: var(--fs-md);
    font-weight: 700;
    line-height: 1.3;
    word-break: break-word;
    min-width: 0;
    max-width: 100%;
    box-sizing: border-box;
  }
  .ot-footer-info {
    display: flex;
    flex-direction: row;
    flex-wrap: wrap;
    gap: 0.45rem 0.85rem;
    align-items: center;
    /* Subtle background tint so the impact strip reads as its own
       region distinct from the buttons + form above. */
    padding: 0.35rem 0.5rem;
    background: rgba(15, 23, 42, 0.40);
    border: 1px solid var(--white-06);
    border-radius: 3px;
  }
  .ot-footer-info:empty { display: none; }
</style>
