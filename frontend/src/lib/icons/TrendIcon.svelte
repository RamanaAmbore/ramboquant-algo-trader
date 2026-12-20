<!-- TrendIcon — baseline + rising line (chart / trend). Shared by ChartModal, PageHeaderActions, SymbolPanel. -->
<script>
  let { size = 13, 'class': klass = '', strokeWidth = 1.9 } = $props();
</script>
<svg viewBox="0 0 16 16" width={size} height={size} aria-hidden="true" class={klass}>
  <path d="M2 13h12M3 11l3-4 3 2 4-6" fill="none" stroke="currentColor" stroke-width={strokeWidth}
        stroke-linecap="round" stroke-linejoin="round" />
</svg>
