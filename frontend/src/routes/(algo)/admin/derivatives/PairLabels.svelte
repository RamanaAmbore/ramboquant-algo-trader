<script>
  /** C1.. (needs closing) and N1.. (netted pair) labels of a position row (issue 179);
   *  a click explains the id without activating the row. */
  import InfoHint from '$lib/InfoHint.svelte';
  import { labelHelp } from '$lib/data/expiryBuckets.js';
  let { closeId = null, netId = null, reason = '' } = $props();

  let _anchor = $state(/** @type {HTMLElement | null} */ (null));
  let _openId = $state('');
  const _toggle = (e, id) => {
    e.stopPropagation();
    _anchor = e.currentTarget;
    _openId = _openId === id ? '' : id;
  };
</script>

{#each [closeId, netId].filter(Boolean) as id (id)}
  <button type="button" class="pair-label" class:pair-label-close={id === closeId}
    aria-label="What does {id} mean?" aria-expanded={_openId === id}
    onclick={(e) => _toggle(e, id)}
    onkeydown={(e) => { if (e.key === 'Enter' || e.key === ' ') e.stopPropagation(); }}>{id}</button>
{/each}
{#if _openId}
  <InfoHint popup hideButton panel id={`pair-help-${_openId}`} anchor={_anchor}
    bind:open={() => !!_openId, (v) => { if (!v) _openId = ''; }}
    title={_openId} text={labelHelp(_openId, reason)} />
{/if}

<style>
  .pair-label {
    padding: 0 0.25rem;
    border: 1px solid currentColor;
    border-radius: var(--btn-radius);
    background: transparent;
    cursor: pointer;
    font-size: var(--fs-2xs);
    font-weight: 800;
    font-family: var(--font-numeric);
    color: var(--algo-slate);
  }
  .pair-label-close { color: var(--algo-amber); }
</style>
