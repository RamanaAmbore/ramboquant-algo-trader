<script>
  /** Heading above the first row of a bucket in Exp Close / Paired (issue 179):
   *  label (click to explain), row count and a short hint. */
  import InfoHint from '$lib/InfoHint.svelte';
  import { BUCKET_LABEL, BUCKET_HINT, bucketHelp } from '$lib/data/expiryBuckets.js';
  let { bucket, rows = [] } = $props();

  const _rows = $derived(rows.filter((r) => r._bucket === bucket));
  let _anchor = $state(/** @type {HTMLElement | null} */ (null));
  let _open = $state(false);
</script>

<div class="bucket-head bucket-head-{bucket}" data-bucket={bucket}>
  <span class="bucket-head-text">
    <button type="button" class="bucket-head-label" bind:this={_anchor}
      aria-label="What does {BUCKET_LABEL[bucket]} mean?" aria-expanded={_open}
      onclick={(e) => { e.stopPropagation(); _open = !_open; }}>{BUCKET_LABEL[bucket]}</button>
    <span class="bucket-head-count">{_rows.length}</span>
    <span class="bucket-head-hint">{BUCKET_HINT[bucket]}</span>
  </span>
  <InfoHint popup hideButton panel id={`bucket-help-${bucket}`} anchor={_anchor} bind:open={_open}
    title={BUCKET_LABEL[bucket]} text={bucketHelp(bucket, _rows)} />
</div>

<style>
  .bucket-head {
    grid-column: 1 / -1;
    padding: 0.2rem 0.7rem;
    font-size: var(--fs-2xs);
    color: var(--algo-slate);
    background: color-mix(in srgb, var(--algo-slate) 10%, transparent);
  }
  .bucket-head-text {
    position: sticky; left: 0.7rem;
    display: inline-flex; flex-wrap: wrap; align-items: baseline; gap: 0.4rem;
    max-width: calc(var(--cand-vw, 100vw) - 1.4rem);
  }
  .bucket-head-label {
    background: transparent; border: none; padding: 0; margin: 0; cursor: pointer;
    font: inherit; font-weight: 800; letter-spacing: 0.06em; text-transform: uppercase; color: inherit;
  }
  .bucket-head-label:hover, .bucket-head-label:focus-visible { text-decoration: underline; }
  .bucket-head-count { font-family: var(--font-numeric); font-weight: 700; font-variant-numeric: tabular-nums; }
  .bucket-head-hint { font-style: italic; opacity: 0.6; }
  .bucket-head-close { color: var(--algo-amber); background: color-mix(in srgb, var(--algo-amber) 10%, transparent); }
</style>
