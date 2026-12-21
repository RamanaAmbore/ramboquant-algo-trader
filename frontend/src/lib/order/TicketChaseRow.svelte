<script>
  /** A2: inline CHASE toggle + aggressiveness picker above the depth ladder. */
  import ChaseAggPicker from './ChaseAggPicker.svelte';

  let { chase: _chase, chaseAgg: _chaseAgg, onSetChase: _setChase, onSetChaseAgg: _setChaseAgg } = $props();
</script>

<div class="ot-chase-row">
  <label class="ot-chase-toggle"
         title={_chase
           ? 'Chase ON — re-quote the limit each tick until filled'
           : 'Chase OFF — order rests at the initial limit; fills only if the market crosses'}>
    <input type="checkbox" checked={_chase}
           onchange={(e) => _setChase(/** @type {HTMLInputElement} */ (e.currentTarget).checked)} />
    <span class="ot-chase-label" class:on={_chase}>CHASE</span>
  </label>
  {#if _chase}
    <ChaseAggPicker value={_chaseAgg} onChange={_setChaseAgg} />
  {/if}
</div>

<style>
  /* A2: CHASE row — placed above the depth ladder */
  .ot-chase-row {
    display: flex;
    align-items: center;
    gap: 0.5rem;
    margin: 0.3rem 0 0.2rem;
    flex-wrap: wrap;
  }
  /* Chase toggle — left-aligned per the site-wide alignment rule
     (2026-09 audit): only header-group / expand-collapse / full-
     screen / default-size elements are right-anchored. Native
     checkbox + label pill; the label tints amber when ON to match
     the rest of the ticket's "active state" treatment. */
  .ot-chase-toggle {
    display: inline-flex;
    align-items: center;
    gap: 0.3rem;
    cursor: pointer;
    user-select: none;
  }
  .ot-chase-toggle input[type="checkbox"] {
    accent-color: var(--algo-amber);
    width: 0.85rem;
    height: 0.85rem;
    cursor: pointer;
  }
  .ot-chase-label {
    font-family: monospace;
    font-size: var(--fs-md);
    font-weight: 700;
    letter-spacing: 0.05em;
    padding: 0.15rem 0.4rem;
    border-radius: 3px;
    border: 1px solid var(--white-12);
    color: var(--text-muted);
    background: var(--white-04);
  }
  .ot-chase-label.on {
    background: var(--algo-amber-bg-hover);
    border-color: var(--algo-amber-border);
    color: var(--c-action);
  }
</style>
