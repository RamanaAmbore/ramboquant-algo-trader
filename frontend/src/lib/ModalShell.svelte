<!--
  ModalShell — reusable overlay shell for all modal dialogs.
  Owns: fixed inset backdrop, Esc key close, optional click-outside
  close, optional portal to document.body.
  Panel content goes in the children snippet slot.

  Usage:
    <ModalShell {open} {onClose} ariaLabel="My dialog">
      <div class="my-panel">...</div>
    </ModalShell>

  Props:
    open         — whether the overlay is rendered
    onClose      — () => void called on Esc or backdrop click
    ariaLabel    — accessible name for the dialog (default 'Dialog')
    usePortal    — portal node to document.body (default true)
    clickOutside — backdrop click closes (default true)
    size         — OPT-IN panel width: sm | md | lg | full (maps to the
                   --modal-w-* tokens, capped to the viewport so a 320px
                   phone never overflows). Omitted = no width applied; the
                   caller's panel sizes itself exactly as before.
    zIndex       — CSS z-index; override for stacking (default
                   var(--z-modal)).
                   Accepts a number OR a `var(--token)` string — pass
                   one of the app.css z-index-scale tokens (e.g.
                   "var(--z-modal-critical)") when the caller needs a
                   named tier rather than a bare literal.
    dim          — show dark backdrop (default true); false = transparent
    passthrough  — pointer-events:none on overlay (default false); panel
                   content restores pointer-events automatically
    children     — panel content snippet
-->
<script>
  import { portal } from '$lib/portal';
  import { modalSizeWidth, MODAL_DEFAULT_Z } from '$lib/utils/uiPrimitives.js';

  /** @type {{ open?: boolean, onClose?: (() => void) | null,
   *           ariaLabel?: string, usePortal?: boolean,
   *           clickOutside?: boolean, zIndex?: number | string, size?: string,
   *           dim?: boolean, passthrough?: boolean, children?: any }} */
  let {
    open         = false,
    onClose      = null,      // () => void
    ariaLabel    = 'Dialog',  // accessible name — callers should override
    usePortal    = true,      // portal to document.body
    clickOutside = true,      // click on backdrop closes
    zIndex       = MODAL_DEFAULT_Z, // caller overrides for stacking — number or var(--token)
    size         = '',        // opt-in width: sm | md | lg | full
    dim          = true,      // false = transparent backdrop
    passthrough  = false,     // true = pointer-events:none on overlay
    children,
  } = $props();

  const sizeWidth = $derived(modalSizeWidth(size));

  // Use svelte:window so Esc fires regardless of where focus sits —
  // portaled overlays are outside the normal DOM tree and won't receive
  // keydown unless focus is explicitly moved into them.
  function handleWindowKey(e) {
    if (open && e.key === 'Escape') onClose?.();
  }

  function handleBackdrop(e) {
    if (clickOutside && e.target === e.currentTarget) onClose?.();
  }
</script>

<svelte:window onkeydown={handleWindowKey} />

{#if open}
  <!-- svelte-ignore a11y_no_noninteractive_element_interactions -->
  <!-- svelte-ignore a11y_interactive_supports_focus -->
  <!-- svelte-ignore a11y_click_events_have_key_events -->
  <div
    class="ms-overlay"
    class:ms-dim={dim}
    class:ms-passthrough={passthrough}
    class:ms-sized={!!sizeWidth}
    style="z-index:{zIndex}{sizeWidth ? `;--ms-w:${sizeWidth}` : ''}"
    use:portal={usePortal}
    role="dialog"
    aria-modal="true"
    aria-label={ariaLabel}
    tabindex="-1"
    onclick={handleBackdrop}
  >
    {@render children()}
  </div>
{/if}

<style>
  .ms-overlay {
    position: fixed;
    inset: 0;
    display: flex;
    align-items: center;
    justify-content: center;
    /* background and backdrop-filter controlled by modifier classes */
  }
  .ms-dim         { background: var(--overlay-backdrop); backdrop-filter: var(--overlay-backdrop-blur); }
  .ms-passthrough { pointer-events: none; }
  /* size prop (opt-in): the direct child panel takes the token width, never
     wider than the viewport minus a gutter (320px-safe). */
  .ms-sized > :global(*) {
    width: var(--ms-w);
    max-width: calc(100vw - 1rem);
    max-height: calc(100dvh - 1rem);
    min-width: 0;
  }
  /* Panel content must restore pointer events when overlay is passthrough */
  :global(.ms-passthrough) > * { pointer-events: auto; }
</style>
