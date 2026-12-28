<script>
  // Country choice placed before anything country-scoped that it edits.
  import { onMount } from 'svelte';
  import Select from '$lib/Select.svelte';
  import { fetchSettingCountries } from '$lib/api';
  import { countryList, DEFAULT_COUNTRY } from '$lib/data/settingsCountry.js';

  let { value = DEFAULT_COUNTRY, onchange, testid } = $props();
  let countries = $state([DEFAULT_COUNTRY]);
  onMount(async () => {
    try { countries = countryList(await fetchSettingCountries()); } catch (_) { /* default only */ }
  });
</script>

<div class="flex items-center gap-2 text-[length:var(--fs-md)]" data-testid={testid}>
  <span class="text-[var(--c-muted)]">Country</span>
  <div class="w-24">
    <Select ariaLabel="Country" {value} onValueChange={(v) => { if (v !== value) onchange?.(v); }}
            options={countries.map((c) => ({ value: c, label: c }))} />
  </div>
</div>
