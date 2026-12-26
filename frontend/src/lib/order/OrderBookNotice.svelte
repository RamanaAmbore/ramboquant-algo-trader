<script>
  // Honest status notes above the order cards (#56 G8, G17): rows that are the
  // last snapshot because an account's broker fetch failed, and rows from a past
  // session still showing a working state (not confirmed at the broker).
  import { ordersStaleAccounts, algoFeedCapped, countPastSessionOpen } from '$lib/data/ordersNotice.js';
  let { rows = [] } = $props();
  const pastOpen = $derived(countPastSessionOpen(rows));
  const stale = $derived($ordersStaleAccounts);
  const capped = $derived($algoFeedCapped);
</script>

{#if stale.length > 0 || pastOpen > 0 || capped > 0}
  <div class="obn" role="status" data-testid="order-book-notice">
    {#if stale.length > 0}
      <span class="obn-item" data-kind="stale">
        Last known orders for {stale.join(', ')}: the broker could not be read.
      </span>
    {/if}
    {#if pastOpen > 0}
      <span class="obn-item" data-kind="past-session">
        {pastOpen} order{pastOpen === 1 ? '' : 's'} from a previous session still show{pastOpen === 1 ? 's' : ''} open and
        {pastOpen === 1 ? 'is' : 'are'} not confirmed at the broker.
      </span>
    {/if}
    {#if capped > 0}
      <span class="obn-item" data-kind="feed-cap">Showing the last {capped} algo orders; older ones are not listed.</span>
    {/if}
  </div>
{/if}

<style>
  .obn { display: flex; flex-direction: column; gap: 2px; padding: 4px 8px;
         font-size: var(--fs-xs); color: var(--algo-amber-text);
         background: var(--algo-amber-bg-soft); }
</style>
