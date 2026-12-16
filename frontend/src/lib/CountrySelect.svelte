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
  /* ONE width everywhere (operator, 2026-12-16: the Derivatives picker was wider
     than the order ticket's — "smaller, like in order, consistent across all
     pages"). The component owns it, so a host can no longer drift: it is a
     fixed 3.6rem (fits the 2-letter code + caret), not min-width, so a flex
     parent that stretches its children cannot widen it. flex-basis stays
     `auto` (width governs): a `flex: 0 0 3.6rem` basis becomes the HEIGHT in a
     column-flex host (Derivatives `.opt-field`), which pushed the trigger 33px
     off the row's baseline. Host wrappers that also set a width must use this value. */
  .country-select { flex: 0 0 auto; width: 3.6rem; min-width: 3.6rem; max-width: 3.6rem; }
  .country-select :global(.rbq-select-trigger) { width: 100%; }
</style>
