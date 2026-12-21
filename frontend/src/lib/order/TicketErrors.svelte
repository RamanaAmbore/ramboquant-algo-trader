<script>
  /** Inline validation / submit-error / missing-draft banners under the ticket body. */
  import InfoHint from '$lib/InfoHint.svelte';

  let { shownErr: _shownErr, submitErr, submitErrFull, draftMissing: _draftMissing } = $props();
</script>

{#if _shownErr}
  <div class="ot-err">{_shownErr}</div>
{/if}
{#if submitErr}
  <!-- Surface backend rejections (preflight 422, 503, broker errors)
       inline. Silent failure was causing operators to believe orders
       had been placed when they hadn't. R6 fix (2026-09): the ~32-
       char banner is intentionally short (api.js's error-banner
       convention), but a 422 preflight block, a broker rejection, a
       503 lot-size guard, and a chase timeout used to be genuinely
       indistinguishable at that length — the (i) hint expands to the
       full untruncated text when the banner actually cut something. -->
  <div class="ot-err">
    {submitErr}
    {#if submitErrFull}
      <InfoHint text={submitErrFull} popup={true} panel title="Order error" align="right" />
    {/if}
  </div>
{/if}
{#if _draftMissing}
  <!-- B3: draft entry gone — warn before a live order is placed -->
  <div class="ot-warn-draft-missing">Draft no longer exists — submitting will place a live order.</div>
{/if}

<style>
  .ot-err {
    background: var(--c-short-10);
    border: 1px solid var(--algo-red-40);
    color: var(--c-short);
    padding: 0.35rem 0.55rem;
    border-radius: 3px;
    font-size: var(--fs-sm);
    margin: 0.4rem 0;
    /* R6 — layout for the (i) full-detail hint chip beside the
       truncated banner text. */
    display: flex;
    align-items: center;
    gap: 0.35rem;
  }
  /* B3: missing-draft amber notice */
  .ot-warn-draft-missing {
    background: var(--algo-amber-12);
    border: 1px solid var(--algo-amber-40);
    color: var(--c-action);
    padding: 0.35rem 0.55rem;
    border-radius: 3px;
    font-size: var(--fs-sm);
    margin: 0.4rem 0;
  }
</style>
