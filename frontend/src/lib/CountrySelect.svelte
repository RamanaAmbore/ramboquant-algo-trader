<script>
  // CountrySelect — compact shared country picker. Defaults to the global
  // countryScope store; a host may instead pass `value` + `onValueChange`.
  // Always renders (operator wants it visible even with a single country).
  import Select from '$lib/Select.svelte';
  import { countryScope } from '$lib/data/countryScope.svelte.js';
  import { countriesAvailable } from '$lib/data/countryMath.js';

  let {
    /** @type {string | undefined} */
    value = undefined,
    /** @type {((v: string) => void) | undefined} */
    onValueChange = undefined,
    ariaLabel = 'Country',
    disabled = false,
  } = $props();

  const _cur = $derived(value !== undefined ? value : countryScope.selected);
  const _opts = countriesAvailable().map((c) => ({ value: c, label: c }));

  function _pick(/** @type {any} */ v) {
    const s = String(v);
    if (onValueChange) onValueChange(s);
    if (value === undefined) countryScope.set(s);
  }
</script>

<div class="country-select" data-testid="country-select">
  <Select options={_opts} value={_cur} onValueChange={_pick} {ariaLabel} {disabled} placeholder="IN" />
</div>

<style>
  .country-select { flex: 0 0 auto; min-width: 3.4rem; }
  .country-select :global(.rbq-select-trigger) { width: 100%; }
</style>
