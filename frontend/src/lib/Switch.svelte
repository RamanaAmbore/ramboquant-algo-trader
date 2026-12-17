<!--
  Switch — accessible on/off toggle (native checkbox with role="switch").
  Bindable `checked`. Track/knob are CSS only, so the real input keeps
  keyboard + screen-reader behaviour.

  Props:
    checked   — bindable boolean
    disabled  — boolean
    label     — visible label text (also the accessible name)
    ariaLabel — accessible name when no visible label
    onchange  — (checked:boolean) => void
-->
<script>
  import { nextChecked } from '$lib/utils/uiPrimitives.js';

  /** @type {{ checked?: boolean, disabled?: boolean, label?: string, ariaLabel?: string, onchange?: ((v:boolean)=>void)|null }} */
  let { checked = $bindable(false), disabled = false, label = '', ariaLabel = '', onchange = null } = $props();

  function handle(e) {
    checked = nextChecked(checked, e.currentTarget.checked);
    onchange?.(checked);
  }
</script>

<label class="sw" class:sw-disabled={disabled}>
  <input type="checkbox" role="switch" class="sw-input" {checked} {disabled}
         aria-checked={checked} aria-label={label ? undefined : (ariaLabel || undefined)}
         onchange={handle} />
  <span class="sw-track" aria-hidden="true"><span class="sw-knob"></span></span>
  {#if label}<span class="sw-label">{label}</span>{/if}
</label>

<style>
  .sw { display: inline-flex; align-items: center; gap: var(--sp-3); cursor: pointer; position: relative; max-width: 100%; }
  .sw-disabled { opacity: var(--btn-disabled-opacity); cursor: not-allowed; }
  .sw-input { position: absolute; opacity: 0; width: 1px; height: 1px; margin: 0; }
  .sw-track {
    position: relative; flex: 0 0 auto;
    width: 1.7rem; height: 0.95rem; border-radius: 9999px;
    background: var(--slate-25); border: 1px solid var(--slate-40);
    transition: var(--btn-transition);
  }
  .sw-knob {
    position: absolute; top: 50%; left: 0.12rem; transform: translateY(-50%);
    width: 0.65rem; height: 0.65rem; border-radius: 50%;
    background: var(--algo-dim); transition: left 0.12s, background-color 0.12s;
  }
  .sw-input:checked + .sw-track { background: var(--algo-amber-bg-strong); border-color: var(--algo-amber-border); }
  .sw-input:checked + .sw-track .sw-knob { left: calc(100% - 0.77rem); background: var(--c-action); }
  .sw-input:focus-visible + .sw-track { outline: 2px solid var(--algo-amber); outline-offset: 2px; }
  .sw-label { font-size: var(--fs-md); color: var(--algo-slate); min-width: 0; }
  :global(.card-theme-cream) .sw-track { background: var(--cream-line); border-color: var(--cream-field-border); }
  :global(.card-theme-cream) .sw-knob { background: var(--cream-card); box-shadow: 0 1px 2px var(--cream-shadow); }
  :global(.card-theme-cream) .sw-input:checked + .sw-track { background: var(--cream-gold-45); border-color: var(--cream-gold); }
  :global(.card-theme-cream) .sw-input:checked + .sw-track .sw-knob { background: var(--cream-gold); }
  :global(.card-theme-cream) .sw-label { color: var(--cream-text); }
  @media (prefers-reduced-motion: reduce) { .sw-knob { transition: none; } }
</style>
