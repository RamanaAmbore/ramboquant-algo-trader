<script>
  import SeoHead from '$lib/SeoHead.svelte';
  import PerformancePage from '$lib/PerformancePage.svelte';

  // /performance is now the position + holdings page only. The
  // Market Summary + News-feed tabbed card that used to sit
  // beneath the grids was removed — operators wanted the page to
  // stay focused on the book. The same content lives on /market
  // (Daily Market Report) and the LogPanel News tab on the algo
  // side, so nothing is gone, just decoupled.
</script>

<SeoHead title="Live Portfolio Performance | RamboQuant Analytics"
  description="Real-time view of RamboQuant's holdings, positions, and portfolio P&amp;L."
  path="/performance" />

<div class="card-theme-cream">
  <PerformancePage showGridControls={false} showHistoricalPnl={true} />
</div>
