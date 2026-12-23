<!--
  OrderBookAccountSelect — the account dropdown in the /orders Order Book header.
  Lists the accounts present in `rows` (canonical display order); renders nothing
  for a single account. `accountDisplayOrder` is a legacy store, bridged through
  $state + subscribe so the derived below tracks it (same as LogPanel).
-->
<script>
  import { onDestroy } from 'svelte';
  import ActivityAccountSelect from '$lib/ActivityAccountSelect.svelte';
  import { accountDisplayOrder, sortAccountsBy } from '$lib/data/accountSort.js';

  let { rows = /** @type {any[]} */ ([]), value = $bindable(/** @type {string[]} */ ([])) } = $props();

  let order = $state(/** @type {Record<string,number>} */ ({}));
  onDestroy(accountDisplayOrder.subscribe(m => { order = m; }));
  const accounts = $derived(sortAccountsBy([...new Set((rows || []).map(o => String(o?.account || '').trim()).filter(Boolean))], order));
</script>

<ActivityAccountSelect bind:value availableAccounts={accounts} />
