<script>
  // Bottom legend row of OptionsPayoff.svelte (dart / curve / breakeven / spot
  // keys plus the decision chips). Pure render.
  import PayoffDecisionChips from '$lib/payoff/PayoffDecisionChips.svelte';

  /** @type {{ dayPnl: number|null|undefined, intermediatePaths: any[], decision: any }} */
  let { dayPnl, intermediatePaths, decision } = $props();
</script>

<div class="payoff-legend">
  <!-- Legend: Today / Day / Exp P&L darts (colour-matched to the on-chart
       darts; Day gated on `dayPnl != null` like its dart), then Breakeven /
       Spot keys. Day P&L's violet dart sits at its level on the lifetime-P&L
       axis, not on either curve (see its `title=`). History: docs/reference/frontend-ui.md. -->
  <span class="legend-item">
    <span class="legend-dart legend-dart-today"></span>
    Today P&L
  </span>
  {#if dayPnl != null}
    <span class="legend-item"
          title="Today's ₹ move, plotted at its level on the P&L axis — not a point on either curve.">
      <span class="legend-dart legend-dart-actual"></span>
      Day P&L
    </span>
  {/if}
  {#each intermediatePaths as ip (ip.elapsed)}
    <!-- Intermediate-DTE legend chips render in temporal order
         between Today and Expiry. Stroke colour matches the
         chart line so the operator can pair label → curve at
         a glance. -->
    <span class="legend-item">
      <span class="legend-line legend-mid"
            style="border-top-color: {ip.color}"></span>
      {ip.label}
    </span>
  {/each}
  <span class="legend-item">
    <span class="legend-dart legend-dart-expiry"></span>
    Exp P&L
  </span>
  <span class="legend-item legend-be">
    <span class="legend-mark legend-be-mark"></span>
    Breakeven
  </span>
  <span class="legend-item">
    <span class="legend-mark legend-spot-mark"></span>
    Spot
  </span>
  {#if decision}<PayoffDecisionChips />{/if}
  <!-- Spot anchor chip / rolls-in-N-days chip removed from the
       legend per operator request. The anchor contract is still
       surfaced in the stat-overlay (top-left) `anchor` line for
       operators who need to see which contract is driving the
       spot proxy; the legend-side duplicate was noise next to
       the SPOT readout. -->
  <!-- Holdings toggle moved out of this bottom legend row into the
       chart canvas's top-right corner (iteration 3, stacked with
       Draft) — see the `.payoff-toggle-stack` block at the top of
       `.payoff-svg-stack` above. Narrows this row, reclaiming the
       bottom-strip whitespace the operator asked for; every other
       legend chip (Today/Day/Exp P&L/Breakeven/Spot) is unchanged. -->
</div>

<style>
  .payoff-legend {
    display: flex;
    gap: 0.9rem;
    flex-wrap: wrap;
    align-items: center;
    /* Snug against the SVG bottom — the x-axis labels inside SVG
       provide enough breathing room above the legend. The earlier
       0.3rem margin + 0.4rem padding + border combination left a
       visible empty band between the labels and the legend. */
    padding-top: 0.15rem;
    font-size: var(--fs-md);
    font-family: monospace;
    color: var(--algo-slate);
    margin-top: 0;
  }
  .legend-item {
    display: inline-flex;
    align-items: center;
    gap: 0.35rem;
  }
  .legend-line {
    width: 16px;
    height: 0;
  }
  /* Dart-style legend marker (2026-11-26) — replaces the old
     `.legend-today`/`.legend-expiry` line swatches (now dead; deleted)
     for the three at-current-spot quantities (Theoretical/Market/Exp
     P&L), each coloured to match its own on-chart dart (amber/violet/
     sky). Two pseudo-elements replicate the dart's own ring+fill —
     identical opacity values (0.55 ring / 0.85 fill) and the same
     `#0c1830` fill-stroke the chart's `<circle r="3" stroke="#0c1830">`
     uses — so the legend key and the chart marker read as the same
     visual language, just smaller. `currentColor` lets one rule serve
     all three hues via a `color` override per modifier class, with no
     literal duplicated across them. Breakeven/Spot keep their existing
     `.legend-mark` vertical-dash treatment, unchanged (out of scope —
     they are not point-value darts). */
  .legend-dart {
    position: relative;
    display: inline-block;
    width: 12px;
    height: 12px;
    flex-shrink: 0;
  }
  .legend-dart::before {
    content: '';
    position: absolute;
    inset: 0;
    border-radius: 50%;
    border: 1.25px solid currentColor;
    opacity: 0.55;
  }
  .legend-dart::after {
    content: '';
    position: absolute;
    top: 3px; right: 3px; bottom: 3px; left: 3px;
    border-radius: 50%;
    background: currentColor;
    opacity: 0.85;
    box-shadow: 0 0 0 1px var(--navy-ink);
  }
  .legend-dart-today  { color: var(--c-action); }
  .legend-dart-expiry { color: var(--c-sky); }
  .legend-dart-actual { color: var(--algo-violet); }
  /* Intermediate-DTE swatch — the stroke colour comes inline via
     `style="border-top-color: …"` because each slice gets its own
     interpolated hsl(). Dashed, matching the chart curve. */
  .legend-mid    { border-top: 1.5px dashed var(--c-action); }
  .legend-mark {
    display: inline-block;
    width: 0;
    height: 12px;
  }
  /* O1: legend spot mark thinned to match the subtle 1px chart line */
  .legend-spot-mark { border-left: 1px solid rgba(34,211,238,0.4); }
  .legend-be-mark   { border-left: 2px dashed var(--algo-amber-text); }
  /* Solid swatch for the spot legend — visually pairs with the
     SOLID cyan vertical drawn at the spot price (BE is dashed
     cream, σ ticks are dashed amber/light-blue). */
</style>
