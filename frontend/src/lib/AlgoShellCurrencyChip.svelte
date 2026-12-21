<script>
  import NavCombobox from '$lib/NavCombobox.svelte';
  let { items, triggerText, onpick } = $props();
</script>

<div class="currency-combo-wrap">
  <NavCombobox prefix="currency" minWidth="6rem" {items} {onpick}>
    {#snippet trigger({ toggle, open })}
      <button class="currency-trigger"
              onclick={toggle}
              aria-haspopup="listbox"
              aria-expanded={open}
              title="Display currency — converts shown money values using a daily exchange rate (display-only, never a trading input)">
        {triggerText}
        <svg width="8" height="8" viewBox="0 0 10 6" fill="none" class="mode-trigger-caret">
          <path d="M1 1l4 4 4-4" stroke="currentColor" stroke-width="1.5"
                stroke-linecap="round" stroke-linejoin="round"/>
        </svg>
      </button>
    {/snippet}
  </NavCombobox>
  <!-- Dropdown itself renders ONCE, consolidated below — same
       rationale as the mode dropdown's own comment. -->
</div>

<style>
  /* ── Currency selector combobox ───────────────────────────────────────
     Sibling control to the execution-mode combobox above, same
     structural shape (wrap / trigger / overlay / dropdown / item) but
     deliberately its own class names + its own, simpler pill style —
     no per-mode `data-mode` colour variants and no `.algo-mode-badge::
     before` pulsing status dot (that dot signals live/paper/etc.
     engine state; a currency pick has no comparable "status" to
     pulse). Modelled on `.broker-chip`'s plain pill shape instead. */
  .currency-combo-wrap {
    position: relative;
    display: inline-flex;
    flex-direction: column;
    align-items: flex-end;
    margin-right: 0.3rem;
    flex-shrink: 0;
  }


  .currency-trigger {
    display: inline-flex;
    align-items: center;
    gap: 0.3rem;
    height: 1.4rem;
    padding: 0 0.55rem;
    border-radius: 9999px;
    font-family: var(--font-numeric);
    font-size: var(--fs-sm);
    font-weight: 700;
    letter-spacing: 0.04em;
    color: var(--c-info);
    background: var(--btn-sky-bg);
    border: 1.5px solid var(--c-info);
    cursor: pointer;
    white-space: nowrap;
    outline: none;
    transition: filter 0.08s;
  }


  .currency-trigger:hover  { filter: brightness(1.2); }


  .currency-trigger:active { filter: brightness(0.85); }
  .mode-trigger-caret  { flex-shrink: 0; opacity: 0.7; pointer-events: none; }

</style>
