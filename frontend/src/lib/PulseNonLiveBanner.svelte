<script>
  /**
   * Non-live positions banner extracted from MarketPulse.svelte (markup + its
   * scoped styles moved together). `mode` is 'sim' | 'paper'.
   * @type {{ mode: string }}
   */
  let { mode } = $props();
</script>

<!--
    Sprint 23 (execution-mode architecture rework) — unmissable,
    full-width banner spanning the grid itself. Deliberately MORE
    prominent than SessionOwnershipBanner.svelte (navbar-adjacent,
    site-wide, narrower wording) — this one exists specifically so an
    operator looking at the MAIN TRADING GRID is never left to infer
    from a thin top-of-page strip that the numbers below are
    fabricated. Scoped to POSITIONS only (the one data class the
    backend actually swaps) — never implies holdings/watchlist/movers
    are also synthetic, which they are not.
  -->
<div
  class="mp-nonlive-banner"
  data-mode={mode}
  data-testid="pulse-non-live-banner"
  role="alert"
>
  <span class="mode-pill mode-pill-{mode}">{mode.toUpperCase()}</span>
  <span class="mp-nonlive-text">
    ⚠ POSITIONS below are {mode === 'sim' ? 'SIMULATED' : 'PAPER'} data from the
    active {mode} session — not your real broker positions. Holdings and watchlist stay live.
  </span>
</div>

<style>
  /* Sprint 23 — unmissable full-width banner spanning the grid, shown
     whenever the positions grid is showing the paper/sim engine's own
     synthetic book. Reuses the exact .mode-pill-sim/.mode-pill-paper
     color tokens (app.css) already established for this vocabulary
     elsewhere (navbar MODE_COLOR, ChaseCard, OrderTimelineDrawer) —
     deliberately NOT a new palette. Bolder/louder than
     SessionOwnershipBanner.svelte (thin, navbar-adjacent, site-wide) by
     design: solid border + larger text, directly above the grid it
     describes, not a thin top-of-page strip. */
  .mp-nonlive-banner {
    display: flex;
    align-items: center;
    gap: 0.6rem;
    width: 100%;
    padding: 0.55rem 0.9rem;
    margin-bottom: 0.4rem;
    border-radius: 4px;
    border-width: 2px;
    border-style: solid;
    font-family: var(--font-numeric);
  }
  .mp-nonlive-banner[data-mode='sim'] {
    background: var(--algo-green-bg-mid);
    border-color: var(--c-long);
  }
  .mp-nonlive-banner[data-mode='paper'] {
    background: var(--algo-sky-bg);
    border-color: var(--algo-sky);
  }
  .mp-nonlive-banner .mode-pill { flex-shrink: 0; margin-right: 0; font-size: var(--fs-sm); }
  .mp-nonlive-text {
    flex: 1;
    min-width: 0;
    font-size: var(--fs-md);
    font-weight: 700;
    color: rgba(226, 232, 240, 0.95);
    line-height: 1.3;
  }
  @media (max-width: 640px) {
    .mp-nonlive-banner { padding: 0.4rem 0.6rem; }
    .mp-nonlive-text { font-size: var(--fs-sm); }
  }
</style>
