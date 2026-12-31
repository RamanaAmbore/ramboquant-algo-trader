<script>
  /** Heading above the first row of a bucket in Exp Close / Paired (#179). */
  import { BUCKET_LABEL } from '$lib/data/expiryBuckets.js';
  let { bucket } = $props();
</script>

<div class="bucket-head bucket-head-{bucket}" data-bucket={bucket}>
  <span class="bucket-head-text">{BUCKET_LABEL[bucket]}</span>
</div>

<style>
  .bucket-head {
    grid-column: 1 / -1;
    padding: 0.2rem 0.7rem;
    font-size: var(--fs-2xs);
    font-weight: 800;
    letter-spacing: 0.06em;
    text-transform: uppercase;
    color: var(--algo-slate);
    background: color-mix(in srgb, var(--algo-slate) 10%, transparent);
  }
  .bucket-head-text { position: sticky; left: 0.7rem; }
  .bucket-head-close { color: var(--algo-amber); background: color-mix(in srgb, var(--algo-amber) 10%, transparent); }
</style>
