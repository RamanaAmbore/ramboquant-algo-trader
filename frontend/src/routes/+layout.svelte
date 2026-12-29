<script>
  import '../app.css';
  import { autoColumnWidths } from '$lib/actions/resizableColumns.js';
  const { children } = $props();
</script>

<svelte:body use:autoColumnWidths />
{@render children()}
