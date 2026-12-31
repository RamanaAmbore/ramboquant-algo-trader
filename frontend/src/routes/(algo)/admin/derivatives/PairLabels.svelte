<script>
  /** C1.. (needs closing) and N1.. (netted pair) labels of a position row (#179). */
  let { closeId = null, netId = null } = $props();
</script>

{#if closeId}<span class="pair-label pair-label-close" title="{closeId}: needs closing">{closeId}</span>{/if}
{#if netId}<span class="pair-label" title="{netId}: netted pair">{netId}</span>{/if}

<style>
  .pair-label {
    padding: 0 0.25rem;
    border: 1px solid currentColor;
    border-radius: 2px;
    font-size: var(--fs-2xs);
    font-weight: 800;
    font-family: var(--font-numeric);
    color: var(--algo-slate);
  }
  .pair-label-close { color: var(--algo-amber); }
</style>
