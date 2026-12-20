<!--
  CloseIcon — × glyph. `size="md"` = 24-grid heroicon X (Toast, layout);
  `size="sm"` = 14-grid compact X (layout, OrderTimelineDrawer).
-->
<script>
  let { size = 'md', px = 12, 'class': klass = '', strokeWidth = 2 } = $props();
  const small = $derived(size === 'sm');
</script>
{#if small}
  <svg viewBox="0 0 14 14" width={px} height={px} aria-hidden="true" class={klass}>
    <path d="M2 2l10 10M12 2L2 12" fill="none" stroke="currentColor" stroke-width={strokeWidth} stroke-linecap="round" />
  </svg>
{:else}
  <svg viewBox="0 0 24 24" width={px} height={px} aria-hidden="true" class={klass}>
    <path d="M6 18L18 6M6 6l12 12" fill="none" stroke="currentColor" stroke-width={strokeWidth} stroke-linecap="round" stroke-linejoin="round" />
  </svg>
{/if}
