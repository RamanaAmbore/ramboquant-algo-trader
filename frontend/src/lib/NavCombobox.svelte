<script>
  /**
   * NavCombobox — shared navbar trigger + portalled listbox, extracted
   * (2026-12-15) from the duplicated execution-mode and currency comboboxes
   * in (algo)/+layout.svelte.
   *
   * Owns: open state, fixed-position coords (from the anchor's
   * getBoundingClientRect(), right-edge aligned so the list escapes every
   * stacking context), the click-catch overlay, and the Escape layer
   * (layerStack.js). The caller supplies the trigger via the `trigger`
   * snippet — `{ toggle, open }` — and the items; it never renders its own
   * dropdown, so the historical duplicate-portal bug (two dropdowns mounted
   * at identical coordinates) cannot recur: each instance renders at most
   * one list, only while its own `open` is true.
   *
   * `prefix` ('mode' | 'currency') adds the legacy hook classes
   * `{prefix}-combo-overlay/-dropdown/-item/-item-active` next to the shared
   * `nav-combo-*` ones (styling lives only on the shared classes).
   */
  import { portal } from '$lib/portal';
  import { pushLayer, popLayer } from '$lib/utils/layerStack.js';

  /**
   * @type {{
   *   items: Array<{ value: string, label: string, color?: string, active?: boolean }>,
   *   prefix: string,
   *   onpick: (value: string) => void,
   *   onopen?: () => void,
   *   minWidth?: string,
   *   open?: boolean,
   *   trigger: import('svelte').Snippet<[{ toggle: () => void, open: boolean }]>,
   * }}
   */
  let { items, prefix, onpick, onopen, minWidth = '6rem', open = $bindable(false), trigger } = $props();

  /** @type {HTMLElement | null} */
  let anchorEl = $state(null);
  /** @type {{ top: number, right: number } | null} */
  let pos = $state(null);

  /** @type {string | null} */
  let _layerId = null;
  $effect(() => {
    if (open) {
      _layerId = pushLayer(() => { open = false; });
    } else if (_layerId) {
      popLayer(_layerId);
      _layerId = null;
    }
  });

  function toggle() {
    if (open) { open = false; return; }
    onopen?.();
    if (anchorEl) {
      const r = anchorEl.getBoundingClientRect();
      pos = { top: r.bottom + 4, right: window.innerWidth - r.right };
    }
    open = true;
  }

  /** @param {string} value */
  function pick(value) {
    open = false;
    onpick(value);
  }
</script>

<span class="nav-combo-anchor" bind:this={anchorEl}>{@render trigger({ toggle, open })}</span>

{#if open && pos}
  <!-- Portalled to document.body so the list escapes every ancestor
       stacking context (z-index alone is insufficient over modals). -->
  <div class="nav-combo-overlay {prefix}-combo-overlay" use:portal role="presentation"
       onclick={() => { open = false; }}></div>
  <ul class="nav-combo-dropdown {prefix}-combo-dropdown" use:portal role="listbox"
      style="top:{pos.top}px; right:{pos.right}px; min-width:{minWidth}">
    {#each items as it (it.value)}
      <li>
        <button class="nav-combo-item {prefix}-combo-item {it.active ? `nav-combo-item-active ${prefix}-combo-item-active` : ''}"
                style={it.color ? `--nc-color: ${it.color}` : undefined}
                role="option" aria-selected={!!it.active}
                onclick={() => pick(it.value)}>
          {it.label}
        </button>
      </li>
    {/each}
  </ul>
{/if}

<style>
  .nav-combo-anchor { display: inline-flex; }
  .nav-combo-overlay {
    position: fixed;
    inset: 0;
    z-index: calc(var(--z-command) + 100);
  }
  .nav-combo-dropdown {
    position: fixed;
    z-index: calc(var(--z-command) + 101);
    background: var(--algo-bg-elev1);
    border: 1px solid rgba(251, 191, 36, 0.25);
    border-radius: 6px;
    box-shadow: 0 8px 20px rgba(0, 0, 0, 0.55);
    list-style: none;
    margin: 0;
    padding: 0.2rem 0;
  }
  .nav-combo-item {
    display: block;
    width: 100%;
    text-align: left;
    padding: 0.28rem 0.65rem;
    font-family: var(--font-numeric);
    font-size: var(--fs-sm);
    font-weight: 600;
    letter-spacing: 0.05em;
    color: var(--nc-color, var(--c-info));
    background: transparent;
    border: none;
    /* Reserve the hover left-edge marker width up front. */
    border-left: 2px solid transparent;
    box-sizing: border-box;
    cursor: pointer;
    transition: background-color 0.06s, border-color 0.06s;
    outline: none;
  }
  .nav-combo-item:hover,
  .nav-combo-item:focus-visible {
    background: rgba(251,191,36,0.15);
    border-left-color: var(--c-action);
  }
  .nav-combo-item-active { font-weight: 800; }
  .nav-combo-item-active::before {
    content: '✓';
    color: var(--c-long);
    margin-right: 0.3rem;
  }
</style>
