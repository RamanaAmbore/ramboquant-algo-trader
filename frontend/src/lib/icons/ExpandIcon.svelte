<!-- ExpandIcon — four outward corner arrows (fullscreen). Shared by FullscreenButton and LogPanel. -->
<script>
  let { size = 13, 'class': klass = '', strokeWidth = 1.5 } = $props();
</script>
<svg viewBox="0 0 16 16" width={size} height={size} aria-hidden="true" class={klass}>
  <path d="M2 6V2h4M14 6V2h-4M2 10v4h4M14 10v4h-4" fill="none" stroke="currentColor"
        stroke-width={strokeWidth} stroke-linecap="round" stroke-linejoin="round" />
</svg>
