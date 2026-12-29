<!-- The HELD orders of a list that has no card per order (activity log), each with Release / Cancel. -->
<script>
  import HeldRowActions from '$lib/order/HeldRowActions.svelte';
  import { heldRowId } from '$lib/data/heldRows.js';

  /** @type {{ rows?: any[], onDone?: () => void }} */
  const { rows = [], onDone = undefined } = $props();
  const held = $derived((rows || []).filter((r) => heldRowId(r)));
</script>

{#if held.length}
  <div class="held-rows" role="group" aria-label="Held orders">
    {#each held as o (heldRowId(o))}
      <div class="held-rows-row">
        <span>{o.transaction_type} {o.quantity} {o.tradingsymbol || o.symbol} ({o.account}) · Pending</span>
        <HeldRowActions order={o} {onDone} />
      </div>
    {/each}
  </div>
{/if}

<style>
  .held-rows { flex: 0 0 auto; max-height: 40%; overflow-y: auto; }
  .held-rows-row {
    display: flex; flex-wrap: wrap; align-items: center; justify-content: space-between;
    gap: 8px; padding: 2px 6px; font-size: var(--fs-sm); color: var(--btn-amber);
  }
  .held-rows-row :global(.held-actions) { margin-top: 0; }
</style>
