<!--
  Notice — inline banner (info | warn | error | success). Same visual
  recipe as StaleBanner (which is the first-load/refresh-failed special
  case); includes a cream-theme path for public pages. Keep text short
  (~25-35 chars) — long detail belongs in `children`.

  Props:
    tone     — info | warn | error | success (default info)
    icon     — override glyph (default per tone)
    children — message content
-->
<script>
  import { noticeClass, noticeRole, noticeIcon } from '$lib/utils/uiPrimitives.js';

  /** @type {{ tone?: string, icon?: string, children?: any }} */
  let { tone = 'info', icon = '', children } = $props();
  const cls = $derived(noticeClass(tone));
  const role = $derived(noticeRole(tone));
  const glyph = $derived(icon || noticeIcon(tone));
</script>

<div class={cls} {role}>
  <span class="notice-icon" aria-hidden="true">{glyph}</span>
  <span class="notice-text">{@render children?.()}</span>
</div>

<style>
  .notice {
    display: flex; align-items: center; gap: var(--sp-3);
    padding: 0.4rem 0.6rem; margin-bottom: var(--sp-4);
    border-radius: 3px; border: 1px solid;
    font-size: var(--fs-md); line-height: 1.3;
  }
  .notice-icon { font-size: var(--fs-xl); flex-shrink: 0; }
  .notice-text { flex: 1; min-width: 0; word-break: break-word; }
  .notice-info    { background: var(--algo-sky-bg);   border-color: var(--algo-sky-border-soft);   color: var(--algo-sky-text); }
  .notice-warn    { background: var(--algo-amber-bg); border-color: var(--algo-amber-border-soft); color: var(--algo-amber-text); }
  .notice-error   { background: var(--algo-red-bg);   border-color: var(--algo-red-border-soft);   color: var(--algo-red-text); }
  .notice-success { background: var(--algo-green-bg); border-color: var(--algo-green-border-soft); color: var(--algo-green-text); }
  :global(.card-theme-cream) .notice-info    { background: var(--cream-blue-bg);  border-color: var(--cream-blue);  color: var(--cream-blue); }
  :global(.card-theme-cream) .notice-warn    { background: var(--cream-amber-bg); border-color: var(--cream-amber); color: var(--cream-amber); }
  :global(.card-theme-cream) .notice-error   { background: var(--cream-red-bg);   border-color: var(--cream-red);   color: var(--cream-red); }
  :global(.card-theme-cream) .notice-success { background: var(--cream-green-bg); border-color: var(--cream-green); color: var(--cream-green); }
</style>
