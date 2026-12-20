<!--
  Pill — small status/side/info chip. One implementation of the
  long/short/info/action/muted/warn/stale tones instead of per-page
  copies. Colours come from the --algo-* alpha tokens (app.css).

  Props:
    tone   — long | short | info | action | muted | warn | stale (default muted)
    size   — sm | md (default sm)
    title  — optional explanatory text, rendered as an InfoHint (i) chip
    children — pill label
-->
<script>
  import InfoHint from '$lib/InfoHint.svelte';
  import { pillClass } from '$lib/utils/uiPrimitives.js';

  /** @type {{ tone?: string, size?: string, title?: string, children?: any }} */
  let { tone = 'muted', size = 'sm', title = '', children } = $props();
  const cls = $derived(pillClass(tone, size));
</script>

<span class="pill-wrap">
  <span class={cls}>{@render children?.()}</span>{#if title}<InfoHint text={title} popup />{/if}
</span>

<style>
  .pill-wrap { display: inline-flex; align-items: center; gap: var(--sp-1); max-width: 100%; }
  .pill {
    display: inline-flex;
    align-items: center;
    max-width: 100%;
    border: 1px solid;
    border-radius: 9999px;
    font-family: var(--font-numeric);
    font-variant-numeric: tabular-nums;
    font-weight: 700;
    letter-spacing: 0.04em;
    text-transform: uppercase;
    line-height: 1.2;
    white-space: nowrap;
    overflow: hidden;
    text-overflow: ellipsis;
  }
  .pill-sm { font-size: var(--fs-xs); padding: 0.05rem 0.4rem; }
  .pill-md { font-size: var(--fs-md); padding: 0.12rem 0.55rem; }
  .pill-long   { color: var(--c-long);   background: var(--algo-green-bg);  border-color: var(--algo-green-border-soft); }
  .pill-short  { color: var(--c-short);  background: var(--algo-red-bg);    border-color: var(--algo-red-border-soft); }
  .pill-info   { color: var(--c-sky);    background: var(--algo-sky-bg);    border-color: var(--algo-sky-border-soft); }
  .pill-action { color: var(--c-action); background: var(--algo-amber-bg);  border-color: var(--algo-amber-border-soft); }
  .pill-warn   { color: var(--algo-orange); background: color-mix(in srgb, var(--algo-orange) 12%, transparent); border-color: color-mix(in srgb, var(--algo-orange) 35%, transparent); }
  .pill-muted  { color: var(--c-muted);  background: var(--algo-muted-bg);  border-color: var(--slate-30); }
  .pill-stale  { color: var(--algo-dim); background: var(--algo-dim-bg);    border-color: var(--slate-25); font-style: italic; }

  /* Public cream pages */
  :global(.card-theme-cream) .pill-long   { color: var(--cream-green); background: var(--cream-green-bg); border-color: var(--cream-green); }
  :global(.card-theme-cream) .pill-short  { color: var(--cream-red);   background: var(--cream-red-bg);   border-color: var(--cream-red); }
  :global(.card-theme-cream) .pill-info   { color: var(--cream-blue);  background: var(--cream-blue-bg);  border-color: var(--cream-blue); }
  :global(.card-theme-cream) .pill-action,
  :global(.card-theme-cream) .pill-warn   { color: var(--cream-amber); background: var(--cream-amber-bg); border-color: var(--cream-amber); }
  :global(.card-theme-cream) .pill-muted,
  :global(.card-theme-cream) .pill-stale  { color: var(--cream-placeholder); background: transparent; border-color: var(--cream-line); }
</style>
