<script>
  // On-chart stat overlay of OptionsPayoff.svelte (LTP / Chg % / Day P&L /
  // Model P&L / Exp P&L / DTE / IV rows). Pure render: every figure is read
  // from the parent's single-sourced derivations, nothing is recomputed here.
  // The root element IS the `.payoff-stats` grid (`.ps-row` is
  // `display: contents`), so no wrapper may be added.
  import InfoHint from '$lib/InfoHint.svelte';
  import { ltpDayClass } from '$lib/format';
  import PayoffDecisionRows from '$lib/payoff/PayoffDecisionRows.svelte';

  /**
   * @type {{
   *   _psHintOpen: Record<string, boolean>, _psHintAnchor: Record<string, HTMLElement>,
   *   _psHintKeydown: (e: KeyboardEvent, fn: () => void) => void, _spotFlash: any,
   *   legCount?: number|null, spot: number|null|undefined, spotState: string, spotStale: boolean,
   *   spotPct: number|null, prevClose: number|null|undefined, spotAnchor: any,
   *   dayPnl: number|null|undefined, modelDayPnl: number|null|undefined,
   *   _spotOutOfView: boolean, _spotInDataRange: boolean, curveAtSpot: any,
   *   realizedPnl: number, dte: number|null|undefined, ivProxy: number|null|undefined,
   *   decision: any, breakevens: any, fmtMoney: (v: number) => string, fmtSpot: (v: number) => string,
   * }}
   */
  let {
    _psHintOpen = $bindable(), _psHintAnchor = $bindable(), _psHintKeydown, _spotFlash,
    legCount, spot, spotState, spotStale, spotPct, prevClose, spotAnchor,
    dayPnl, modelDayPnl, _spotOutOfView, _spotInDataRange, curveAtSpot,
    realizedPnl, dte, ivProxy, decision, breakevens, fmtMoney, fmtSpot,
  } = $props();
</script>

<div class="payoff-stats" data-leg-count={legCount ?? 0} title={legCount != null ? `${legCount} leg${legCount === 1 ? "" : "s"} in the basket` : undefined}>
  {#if spot != null}
    <div class="ps-row">
      <span class="ps-k" bind:this={_psHintAnchor.ltp} role="button" tabindex="0"
            aria-expanded={_psHintOpen.ltp}
            onclick={() => { _psHintOpen.ltp = !_psHintOpen.ltp; }}
            onkeydown={(e) => _psHintKeydown(e, () => _psHintOpen.ltp = !_psHintOpen.ltp)}>LTP
        <InfoHint popup hideButton id="ps-hint-ltp" anchor={_psHintAnchor.ltp} bind:open={_psHintOpen.ltp}
          panel title="LTP" text={spotAnchor?.source === 'futures'
          ? `Spot anchor: ${spotAnchor.contract} (the strategy's actual anchor contract — matches the expiry of its legs, not necessarily the front month). True MCX spot isn't published. Cost-of-carry may differ from a front-month proxy by ₹50-200.`
          : 'Current spot price for the underlying — anchor for every other stat in this overlay'} />
      </span>
      <!-- `.ps-row` is `display: contents`, so its children become
           DIRECT items of the `.payoff-stats` 2-column grid — a bare
           3rd child here would shift every LATER row's cells by one
           column. The stale badge is kept inside a single wrapper
           span (still exactly 2 grid items: the `ps-k` label, this
           wrapper) rather than as a sibling of the value span. -->
      <span class="ps-v-wrap">
        <span class={'ps-v ' + ltpDayClass(spotPct) + ' ' + _spotFlash.classOf('spot')}>{fmtSpot(spot)}</span>
        {#if spotStale}
          <!-- Fix 3 (2026-12-14) — the live tick backing this spot
               hasn't updated in STALE_THRESHOLD_MS
               (symbolStoreArbitration.js, 75s) while the underlying's
               own segment is open. Exact visual convention as
               RefreshButton.svelte's `.rf-tick-stale-badge` (TICKS
               STALE) — copied, not reinvented, per the shared
               staleness pattern this app already has. -->
          <span class="payoff-spot-stale-badge" data-testid="payoff-spot-stale-badge"
                title="Live tick on this contract hasn't updated in 75s+ — spot price may be frozen">
            STALE
          </span>
        {/if}
      </span>
    </div>
    {#if spotPct != null}
      <div class="ps-row">
        <span class="ps-k" bind:this={_psHintAnchor.chg} role="button" tabindex="0"
              aria-expanded={_psHintOpen.chg}
              onclick={() => { _psHintOpen.chg = !_psHintOpen.chg; }}
              onkeydown={(e) => _psHintKeydown(e, () => _psHintOpen.chg = !_psHintOpen.chg)}>Chg %
          <InfoHint popup hideButton id="ps-hint-chg" anchor={_psHintAnchor.chg} bind:open={_psHintOpen.chg}
            panel title="Chg %" text={`Spot % change from previous session close${prevClose != null && Number.isFinite(prevClose) && prevClose > 0 ? " (" + fmtSpot(prevClose) + ")" : ""}`} />
        </span>
        <span class={'ps-v ' + ltpDayClass(spotPct) + ' ' + _spotFlash.classOf('chg')}>
          {spotPct >= 0 ? '+' : ''}{spotPct.toFixed(2)}%
        </span>
      </div>
    {/if}
  {:else if spotState === 'loading'}
    <!-- Fix 1 (2026-12-14) — the curve itself (`payoff`) is already
         rendering (a cached last-good snapshot for this root, or a
         what-if curve), but `spot` for THIS fetch cycle hasn't
         resolved yet. Previously this just silently hid the SPOT
         row — identical to the 'unavailable' case below, giving the
         operator no way to tell "still loading" from "genuinely no
         spot for this underlying." -->
    <div class="ps-row">
      <span class="ps-k">LTP</span>
      <span class="ps-v ps-flat ps-spot-pending" data-testid="payoff-spot-row-loading">
        <span class="payoff-dte-spin" aria-hidden="true">
          <svg viewBox="0 0 16 16" width="11" height="11">
            <circle cx="8" cy="8" r="5.5"
              fill="none" stroke="currentColor" stroke-width="2"
              stroke-linecap="round"
              stroke-dasharray="9 30" />
          </svg>
        </span>
        Resolving…
      </span>
    </div>
  {:else if spotState === 'error'}
    <!-- Fix 1 (2026-12-14) — the strategy fetch for this underlying
         has a confirmed failure; a frozen "Resolving…" would be
         actively misleading here (nothing is in flight that will
         fix this on its own in the next instant — the backend's own
         5s retry loop owns recovery). -->
    <div class="ps-row">
      <span class="ps-k">LTP</span>
      <span class="ps-v ps-neg ps-spot-pending" data-testid="payoff-spot-row-error"
            title="Spot price fetch failed — retrying automatically">
        Unavailable
      </span>
    </div>
  {/if}
  <!-- 2026-12-20 (operator): these five rows duplicate the two bottom
       pills, so they render ONLY while the spot is outside the zoomed/
       panned view (`_spotOutOfView`, the pills' own hide condition);
       with the spot visible the figures live in the pills' click popups. -->
  {#if dayPnl != null && _spotOutOfView}
    <!-- DAY P&L row — sum of today's mark-to-market change across
         enabled candidates. Reconciles with the PositionStrip's
         P∆ chip when the basket covers every position in the
         book. Operator can scan TODAY (lifetime P&L at spot) vs DAY P&L (today's
         intraday move) at a glance. -->
    <div class="ps-row">
      <span class="ps-k" bind:this={_psHintAnchor.dayPnl} role="button" tabindex="0"
            aria-expanded={_psHintOpen.dayPnl}
            onclick={() => { _psHintOpen.dayPnl = !_psHintOpen.dayPnl; }}
            onkeydown={(e) => _psHintKeydown(e, () => _psHintOpen.dayPnl = !_psHintOpen.dayPnl)}>Day P&amp;L
        <InfoHint popup hideButton id="ps-hint-day-pnl" anchor={_psHintAnchor.dayPnl} bind:open={_psHintOpen.dayPnl}
          panel title="Day P&amp;L" text="Today's mark-to-market change on enabled basket positions (baseline-diff Day P&amp;L, live-tick-adjusted). Compare to the PositionStrip's P∆ chip — they match exactly when the basket covers every open position." />
      </span>
      <span class={'ps-v ' + (dayPnl >= 0 ? 'ps-pos' : 'ps-neg')}>
        {fmtMoney(dayPnl)}
      </span>
    </div>
  {/if}
  {#if modelDayPnl != null && _spotOutOfView}
    <!-- DAY MODEL P&L row (2026-12 Wave 2 Fix 10(a)) — portfolio-wide
         frozen-vol Black-Scholes/Black-76 reprice since this
         morning's baseline, over the SAME enabled-leg basket the
         DAY P&L row above uses. Matches NavStrip's "Model P&L" pill
         and the MarketPulse Positions grid's "Model P&L" column
         exactly for the same legs. Deliberately a DIFFERENT concept
         from the "Model P&L" stat row further down this overlay
         (that one is this chart's own theoretical today-curve
         valuation at current spot) — the "Day" prefix here is what
         distinguishes the two; they are not interchangeable. -->
    <div class="ps-row">
      <span class="ps-k" bind:this={_psHintAnchor.dayModelPnl} role="button" tabindex="0"
            aria-expanded={_psHintOpen.dayModelPnl}
            onclick={() => { _psHintOpen.dayModelPnl = !_psHintOpen.dayModelPnl; }}
            onkeydown={(e) => _psHintKeydown(e, () => _psHintOpen.dayModelPnl = !_psHintOpen.dayModelPnl)}>Day Mdl P&amp;L
        <InfoHint popup hideButton id="ps-hint-day-model-pnl" anchor={_psHintAnchor.dayModelPnl} bind:open={_psHintOpen.dayModelPnl}
          panel title="Day Mdl P&amp;L" text="Frozen-vol model Day P&amp;L move since this morning's baseline, summed over enabled legs that have a real model value (same per-row value as the Pulse Positions &quot;Model P&amp;L&quot; column; NavStrip's Model P&amp;L pill additionally substitutes actual Day P&amp;L for legs with no model value, this row never does). Hidden when no enabled leg has one. Distinct from the Model P&amp;L row further down." />
      </span>
      <span class={'ps-v ' + (modelDayPnl >= 0 ? 'ps-pos' : 'ps-neg')}>
        {fmtMoney(modelDayPnl)}
      </span>
    </div>
  {/if}
  <!-- P2-B fix (2026-11-29 audit; corrected same day after an
       operator-caught regression): Mark P&L / Mark Adj / Exp P&L
       now suppress when `spot` falls outside the curve's own DATA
       range (`_spotInDataRange`, declared with `curveAtSpot` above)
       — NOT `sMin`/`sMax` (the dart/pill's VISIBLE zoom/pan window;
       an earlier version of this fix wrongly reused that condition
       here too, which hid these off-chart text readouts on a mere
       drag-pan/zoom even though the data was still in-range). Before
       this fix, these text readouts had NO range guard at all: when
       `payoffSpot` falls outside the backend curve's own grid range
       (e.g. a degenerate/fallback spot the backend anchored the grid
       around, while the live front-month price is a real but
       unrelated number), `interpAt()`'s out-of-range behaviour
       (derivativesMath.js) CLAMPS to the nearest grid edge rather
       than returning null — so a real-looking ₹ number kept
       printing here while the dart/pill were already correctly
       hidden (via their own, legitimately view-window-based guard),
       visibly disagreeing with them. -->
  {#if curveAtSpot && _spotInDataRange && _spotOutOfView}
    {#if curveAtSpot.today_value != null}
    <!-- 2026-12-04 FIX (double-count bug): `curveAtSpot.today_value` is
         built from `adjustedPayoff` (see that $derived above), which
         ALREADY has `realizedPnl` baked in — it is the chart's own
         TODAY-curve value, the same one the amber dart's Y-position
         reads. The original "Model P&L = Mark P&L + Mark Adj" edit
         added `realizedPnl` a SECOND time on top of an already-adjusted
         figure. Fix: "Mark P&L" now shows the true PRE-adjustment value
         (subtract the baked-in offset back out, display-only — this
         does not touch `adjustedPayoff`/the drawn curve), and
         "Model P&L" shows `curveAtSpot.today_value` directly — the
         same value the chart's own curve/dart already draws, so the
         two can never visually disagree again. -->
    <div class="ps-row">
      <span class="ps-k" bind:this={_psHintAnchor.pnl} role="button" tabindex="0"
            aria-expanded={_psHintOpen.pnl}
            onclick={() => { _psHintOpen.pnl = !_psHintOpen.pnl; }}
            onkeydown={(e) => _psHintKeydown(e, () => _psHintOpen.pnl = !_psHintOpen.pnl)}>Mark P&amp;L
        <InfoHint popup hideButton id="ps-hint-pnl" anchor={_psHintAnchor.pnl} bind:open={_psHintOpen.pnl}
          panel title="Mark P&amp;L" text={realizedPnl !== 0
          ? `Position lifetime P&amp;L at the current spot (open + closed legs combined), before adjustment. Model P&amp;L row below shows the adjusted figure that matches the dashboard exactly and the chart's own curve.`
          : "Position lifetime P&amp;L at the current spot — Black-Scholes value of all open legs minus entry cost. NOT today's intraday move — use the Day P&amp;L row above for that."} />
      </span>
      <span class={'ps-v ' + (((curveAtSpot?.today_value ?? 0) - realizedPnl) >= 0 ? 'ps-pos' : 'ps-neg')}>
        {fmtMoney((curveAtSpot?.today_value ?? 0) - realizedPnl)}
      </span>
    </div>
    {#if realizedPnl !== 0}
      <!-- "Model P&L" (2026-12-19: renamed back from "Adj P&L" at the operator's request; the day figure is labelled "Day Mdl P&L" so the two stay distinguishable) — the chart's own already-adjusted TODAY-curve
           value, read directly, never recomputed. Matches the curve
           and dart by construction (same source), and equals
           Mark P&L + Mark Adj mathematically (Mark P&L above is
           derived as today_value - realizedPnl specifically so this
           identity holds for display, without altering the curve
           itself). The offset itself has two contributions:
             - realised P&L from closed positions (qty=0)
             - theoretical-vs-LTP gap on open legs (BS chart
               pricing drifts from market LTP for illiquid
               contracts) -->
      <div class="ps-row">
        <span class="ps-k" bind:this={_psHintAnchor.adj} role="button" tabindex="0"
              aria-expanded={_psHintOpen.adj}
              onclick={() => { _psHintOpen.adj = !_psHintOpen.adj; }}
              onkeydown={(e) => _psHintKeydown(e, () => _psHintOpen.adj = !_psHintOpen.adj)}>Model P&amp;L
          <InfoHint popup hideButton id="ps-hint-adj" anchor={_psHintAnchor.adj} bind:open={_psHintOpen.adj}
            panel title="Model P&amp;L" text="Mark P&amp;L adjusted to match the dashboard exactly — includes realised P&amp;L from today's closed positions plus the theoretical-vs-LTP gap on open legs. Same figure as the chart's own TODAY curve at this spot." />
        </span>
        <span class={'ps-v ' + ((curveAtSpot?.today_value ?? 0) >= 0 ? 'ps-pos' : 'ps-neg')}>
          {fmtMoney(curveAtSpot?.today_value)}
        </span>
      </div>
    {/if}
    {/if}
    <!-- Exp P&L readout (C1 invariant, 2026-10-23 fix) — ALWAYS reads
         curveAtSpot.expiry_value, the identical interpolated backend-
         curve value that positions the expiry dart below (same
         `yOf(curveAtSpot.expiry_value)` expression). There is
         deliberately no second, locally-recomputed Exp P&L figure
         here any more — a caller-supplied override previously let
         this number and the dart visually disagree whenever a leg's
         true backend valuation (MCX multi-month scale_ratio,
         calendar-spread time value, or a futures leg's own live LTP)
         differed from a simple per-leg intrinsic-at-spot sum. See
         docs/reference/frontend-ui.md "Payoff chart Exp P&L basis" for the full history. -->
    <div class="ps-row">
      <span class="ps-k" bind:this={_psHintAnchor.expPnl} role="button" tabindex="0"
            aria-expanded={_psHintOpen.expPnl}
            onclick={() => { _psHintOpen.expPnl = !_psHintOpen.expPnl; }}
            onkeydown={(e) => _psHintKeydown(e, () => _psHintOpen.expPnl = !_psHintOpen.expPnl)}>Exp P&amp;L
        <InfoHint popup hideButton id="ps-hint-exp-pnl" anchor={_psHintAnchor.expPnl} bind:open={_psHintOpen.expPnl}
          panel title="Exp P&amp;L" text="Strategy P&amp;L at expiry for the current spot — the same backend-computed curve value the expiry marker (dart) below is plotted at, plus any locked-in realised P&amp;L from closed/expired legs (ADJ)." />
      </span>
      <span class={'ps-v ' + (curveAtSpot.expiry_value >= 0 ? 'ps-pos' : 'ps-neg')}>
        {fmtMoney(curveAtSpot.expiry_value)}
      </span>
    </div>
  {/if}
  <!-- Max P&L (profit side) sits with Exp / Day P&L: shown only while the spot is out of view. -->
  {#if decision && _spotOutOfView}<PayoffDecisionRows {decision} outOfView />{/if}
  {#if dte != null}
    <div class="ps-row">
      <span class="ps-k" bind:this={_psHintAnchor.dte} role="button" tabindex="0"
            aria-expanded={_psHintOpen.dte}
            onclick={() => { _psHintOpen.dte = !_psHintOpen.dte; }}
            onkeydown={(e) => _psHintKeydown(e, () => _psHintOpen.dte = !_psHintOpen.dte)}>DTE
        <InfoHint popup hideButton id="ps-hint-dte" anchor={_psHintAnchor.dte} bind:open={_psHintOpen.dte}
          panel title="DTE" text="Fractional time remaining until the contract's own exchange close (NSE/NFO/BSE/CDS 15:30 IST; MCX 23:30/23:55 DST-aware) — not a flat calendar-day count. Decreases continuously through the trading day and reaches 0 only at the close itself, so on expiry day this reads a fraction of a day, not a full one." />
      </span>
      <span class="ps-v">{dte.toFixed(2)}</span>
    </div>
  {/if}
  {#if ivProxy != null}
    <!-- σ = strategy's implied volatility (annualised, qty-weighted
         across the option legs). Drives Black-Scholes pricing for
         the today curve and the σ-tick spacing on the x-axis. -->
    <div class="ps-row">
      <span class="ps-k" bind:this={_psHintAnchor.iv} role="button" tabindex="0"
            aria-expanded={_psHintOpen.iv}
            onclick={() => { _psHintOpen.iv = !_psHintOpen.iv; }}
            onkeydown={(e) => _psHintKeydown(e, () => _psHintOpen.iv = !_psHintOpen.iv)}>σ <span class="ps-k-hint">IV</span>
        <InfoHint popup hideButton id="ps-hint-iv" anchor={_psHintAnchor.iv} bind:open={_psHintOpen.iv}
          panel title="IV" text="Implied volatility (annualised %) — qty-weighted IV across the option legs" />
      </span>
      <span class="ps-v">{(ivProxy * 100).toFixed(1)}%</span>
    </div>
  {/if}
  {#if decision && !_spotOutOfView}<PayoffDecisionRows {decision} {breakevens} {spot} iv={ivProxy} {dte} />{/if}
</div>

<style>
  /* Scale the stat overlay to match the magnified chart so the
     numerics stay legible at viewport size. Same ratio the chart
     itself grows by — roughly 1.6× the inline font sizes. */
  :global(.fs-card-on) .payoff-stats {
    font-size: var(--fs-xl);
    padding: 0.55rem 0.85rem;
    column-gap: 0.7rem;
    row-gap: 0.15rem;
    top: 0.7rem;
    left: 0.9rem;
  }
  :global(.fs-card-on) .ps-k     { font-size: 14px; }
  :global(.fs-card-on) .ps-k-hint { font-size: 12px; }
  @media (max-width: 600px) {
    :global(.fs-card-on) .payoff-stats { font-size: var(--fs-lg); }
    :global(.fs-card-on) .ps-k         { font-size: 11px; }
    :global(.fs-card-on) .ps-k-hint    { font-size: 10px; }
  }
  /* On-chart stat overlay — reads the key numerics off the curve so
     the chart is self-contained. Sits top-left, semi-transparent,
     pointer-events disabled so it never blocks the SVG hover/zoom.
     O4: flat appearance — solid navy bg, thin sky-blue border, no
     shadow, no gradient. */
  .payoff-stats {
    position: absolute;
    top: 0.5rem;
    left: 0.6rem;
    display: grid;
    grid-template-columns: max-content max-content;
    column-gap: 0.45rem;
    row-gap: 0.08rem;
    padding: 0.26rem 0.48rem;
    border-radius: 6px;
    background: rgba(15, 23, 42, 0.55);
    border: 1px solid rgba(125,211,252,0.20);
    font-family: var(--font-numeric);
    font-size: var(--fs-md);
    line-height: 1.25;
    /* Sits BETWEEN the bg SVG (z=1, text labels) and the fg SVG
       (z=4, curves). Text labels behind the overlay are covered
       by the stats panel; the curve gets redrawn over the panel
       by the fg SVG so the chart line reads clean across. */
    z-index: 3;
  }
  .ps-row {
    display: contents;
    cursor: pointer;
  }
  .ps-k {
    /* Amber label tier — bumped to 0.6rem (was 9px literal) so the
       overlay text is at the ~10px legibility floor on default DPI. */
    color: var(--c-action);
    letter-spacing: 0.08em;
    font-size: var(--fs-sm);
    font-weight: 700;
    opacity: 0.85;
    align-self: center;
  }
  /* Inline hint after the σ glyph — small "IV" tag clarifies what
     the symbol means without giving up the canonical σ shorthand. */
  .ps-k-hint {
    margin-left: 0.2rem;
    font-size: 9px;
    font-weight: 500;
    color: var(--algo-amber-text);
    opacity: 0.75;
    letter-spacing: 0.06em;
  }
  .ps-v {
    text-align: right;
    font-weight: 700;
    font-size: 10px;
    color: var(--algo-slate);
    font-variant-numeric: tabular-nums;
  }
  /* Grid-item wrapper for the SPOT row's value cell (Fix 3, 2026-12-14) —
     `.ps-row` is `display: contents`, so adding a bare 2nd element next to
     `.ps-v` (the stale badge) would become a 3rd direct grid item and shift
     every later row's columns. Wrapping keeps exactly 2 grid items per row
     while letting the value + badge sit side-by-side inside the 2nd cell. */
  .ps-v-wrap {
    display: inline-flex;
    align-items: center;
    justify-content: flex-end;
    gap: 0.3rem;
  }
  /* Tick-staleness badge on the Payoff chart's own SPOT row (Fix 3,
     2026-12-14) — identical declarations to RefreshButton.svelte's
     `.rf-tick-stale-badge` (amber pill, same palette), reused rather than
     reinvented, per this app's one staleness convention. */
  .payoff-spot-stale-badge {
    display: inline-flex;
    align-items: center;
    padding: 0.05rem 0.3rem;
    border-radius: 9999px;
    font-size: 8px;
    font-weight: 700;
    letter-spacing: 0.02em;
    font-family: var(--font-numeric);
    white-space: nowrap;
    color: var(--c-action);
    background: var(--algo-amber-12);
    border: 1px solid var(--algo-amber-40);
    cursor: default;
  }
  /* Loading/error SPOT-row value cells (Fix 1, 2026-12-14) — inline-flex
     so the small spinner svg (loading) sits beside the "Resolving…"/
     "Unavailable" text without disturbing the 2-column grid cell. */
  .ps-v.ps-spot-pending {
    display: inline-flex;
    align-items: center;
    justify-content: flex-end;
    gap: 0.25rem;
  }
  .ps-v.ps-spot { color: var(--c-sky); }
  /* Day-direction tint on the SPOT readout — green when above
     yesterday's close, red below. Falls through to the neutral
     cyan (`ps-spot-flat`) when prev_close is unavailable. */
  .ps-v.ps-spot-pos  { color: var(--c-long); }
  .ps-v.ps-spot-neg  { color: var(--c-short); }
  .ps-v.ps-spot-flat { color: var(--c-sky); }
  .ps-v.ps-pos  { color: var(--c-long); }
  .ps-v.ps-neg  { color: var(--c-short); }
  /* PREV row sits between SPOT and TDAY; neutral cyan so the eye
     reads SPOT (directional colour) → PREV (anchor) without
     re-tinting itself. */
  .ps-v.ps-flat { color: var(--algo-slate); }
  .payoff-dte-spin {
    display: inline-flex;
    color: var(--algo-slate);
    animation: rbq-spin 0.9s linear infinite;
  }
</style>
