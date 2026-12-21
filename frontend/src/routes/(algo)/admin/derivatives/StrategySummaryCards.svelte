<script>
  // StrategySummaryCards — the Greeks (position) + Risk & EV cards under the
  // Legs panel. Extracted verbatim from derivatives/+page.svelte (no
  // behaviour change). All values are passed in already derived by the
  // parent; the per-field InfoHint open/anchor state is local because no
  // other part of the page reads it. CSS moved with the markup (the
  // opt-side / opt-block / opt-kv* / kv-* classes are used only here).
  import InfoHint from '$lib/InfoHint.svelte';
  import CardHeader from '$lib/CardHeader.svelte';
  import { pctFmt, priceFmt, fmtPctFraction } from '$lib/format';
  import { sumHintKeydown as _sumHintKeydown } from '$lib/data/derivativesPageHelpers.js';

  /** @type {{ strategy: any, mergedGreeks: any, mergedRisk: any, mergedPop: any, mergedEv: any, mergedEvPct: any, ror: number|null, rrRatio: number|null, fmtMoney: (v: number|null|undefined) => string }} */
  let { strategy, mergedGreeks: _mergedGreeks, mergedRisk: _mergedRisk, mergedPop: _mergedPop,
        mergedEv: _mergedEv, mergedEvPct: _mergedEvPct, ror: _ror, rrRatio: _rrRatio, fmtMoney } = $props();
  const fmtPct = fmtPctFraction;

  // Strategy Summary (Greeks / Risk & EV cards) kv-pair tooltips —
  // same field-as-trigger treatment, no separate chip (`.kv-k` is
  // `--fs-sm`, tight inline-flex — no room for a chip beside it).
  let _sumHintOpen = $state({
    delta: false, gamma: false, theta: false, vega: false, rho: false,
    greeksNote: false, riskNote: false,
    rr: false, ror: false, breakevens: false, pop: false, ev: false, evCost: false,
  });
  /** @type {Record<string, HTMLElement|undefined>} */
  let _sumHintAnchor = $state({});
</script>

<aside class="opt-side opt-side-row">

        <div class="algo-status-card cmd-surface p-3 opt-block" data-status="inactive">
          <!-- Title now goes through CardHeader's own `title` prop (same
               `.ch-title` slate/white color every other card — Snapshot,
               Payoff, Legs — uses) instead of the hand-rolled `.opt-block-h`
               amber label, which is what caused this card's heading to
               read in a different color than Snapshot's. The InfoHint
               moves to a plain visible "(i)" trigger in `left()` (no
               `hideButton`/`anchor`) since the title itself is no longer
               the clickable element — matches the convention elsewhere in
               this app: a plain-text label needs its own "(i)" icon,
               an already-interactive label doesn't. -->
          <CardHeader title="Greeks (position)" showControls={false} detectOverflow={false}>
            {#snippet left()}
              <InfoHint popup id="sum-hint-greeks-note"
                panel title="Greeks (position)" text={'Sum of every leg\'s signed-qty Greeks, including +qty per enabled equity-holding leg (long stock = +1 Δ/share). Θ / 𝒱 / Γ / ρ stay option-only since vanilla stock has zero convexity, decay, IV and rate sensitivity.'} />
            {/snippet}
            <!-- Empty middle snippet (2026-11-26 addendum) — CardHeader
                 only renders its `.ch-sep` vertical divider when a
                 `middle` snippet is passed (see CardHeader.svelte:
                 `{#if middle}<span class="ch-sep" .../>{/if}`). Snapshot
                 and Legs both get this divider for free because they
                 pass real middle content (StrategyPicker / the view
                 dropdown); Greeks/Risk had none, so they never got the
                 divider either — confirmed live via screenshot, this is
                 the actual existing convention the operator meant, not
                 a new design. An empty snippet is enough to trigger it;
                 no new CSS needed. -->
            {#snippet middle()}{/snippet}
          </CardHeader>
          <!-- Header-row + value-row grid: the 5 Greek symbols form ONE
               header row, their 5 values form ONE data row directly below,
               each value aligned under its own header. No `.kv-pair`
               wrapper is needed — `.opt-kv-greeks` uses
               `grid-template-columns: repeat(5, ...)` with no explicit
               `grid-row`, so the browser's default row-major
               auto-placement puts these 10 flat children into exactly 2
               rows: the 5 `.kv-k` labels fill row 1, the 5 `.kv-v` values
               fill row 2, each value landing in the same column track as
               its own header. -->
          <div class="opt-kv opt-kv-greeks algo-grid-chrome">
            <span class="kv-k kv-k-greek" bind:this={_sumHintAnchor.delta} role="button" tabindex="0"
                  aria-expanded={_sumHintOpen.delta}
                  onclick={() => { _sumHintOpen.delta = !_sumHintOpen.delta; }}
                  onkeydown={(e) => _sumHintKeydown(e, () => _sumHintOpen.delta = !_sumHintOpen.delta)}>Δ
              <InfoHint popup hideButton id="sum-hint-delta" anchor={_sumHintAnchor.delta} bind:open={_sumHintOpen.delta}
                panel title="Delta (Δ)" text="Delta — net directional exposure. +50 ≈ ₹50 gained per ₹1 spot rise. Includes +qty for enabled equity-holding legs." /></span>
            <span class="kv-k kv-k-greek" bind:this={_sumHintAnchor.gamma} role="button" tabindex="0"
                  aria-expanded={_sumHintOpen.gamma}
                  onclick={() => { _sumHintOpen.gamma = !_sumHintOpen.gamma; }}
                  onkeydown={(e) => _sumHintKeydown(e, () => _sumHintOpen.gamma = !_sumHintOpen.gamma)}>Γ
              <InfoHint popup hideButton id="sum-hint-gamma" anchor={_sumHintAnchor.gamma} bind:open={_sumHintOpen.gamma}
                panel title="Gamma (Γ)" text="Gamma — rate-of-change of delta as spot moves. High Γ = position is becoming more/less directional quickly." /></span>
            <span class="kv-k kv-k-greek" bind:this={_sumHintAnchor.theta} role="button" tabindex="0"
                  aria-expanded={_sumHintOpen.theta}
                  onclick={() => { _sumHintOpen.theta = !_sumHintOpen.theta; }}
                  onkeydown={(e) => _sumHintKeydown(e, () => _sumHintOpen.theta = !_sumHintOpen.theta)}>Θ
              <InfoHint popup hideButton id="sum-hint-theta" anchor={_sumHintAnchor.theta} bind:open={_sumHintOpen.theta}
                panel title="Theta (Θ)" text="Theta — daily decay in rupees. Positive when net short premium. A Θ of −5 = position loses ₹5/day from time decay alone." /></span>
            <span class="kv-k kv-k-greek" bind:this={_sumHintAnchor.vega} role="button" tabindex="0"
                  aria-expanded={_sumHintOpen.vega}
                  onclick={() => { _sumHintOpen.vega = !_sumHintOpen.vega; }}
                  onkeydown={(e) => _sumHintKeydown(e, () => _sumHintOpen.vega = !_sumHintOpen.vega)}>𝒱
              <InfoHint popup hideButton id="sum-hint-vega" anchor={_sumHintAnchor.vega} bind:open={_sumHintOpen.vega}
                panel title="Vega (𝒱)" text="Vega — P&L change per 1% IV move. Positive = long volatility (benefits from IV expansion)." /></span>
            <span class="kv-k kv-k-greek" bind:this={_sumHintAnchor.rho} role="button" tabindex="0"
                  aria-expanded={_sumHintOpen.rho}
                  onclick={() => { _sumHintOpen.rho = !_sumHintOpen.rho; }}
                  onkeydown={(e) => _sumHintKeydown(e, () => _sumHintOpen.rho = !_sumHintOpen.rho)}>ρ
              <InfoHint popup hideButton id="sum-hint-rho" anchor={_sumHintAnchor.rho} bind:open={_sumHintOpen.rho}
                panel title="Rho (ρ)" text="Rho — sensitivity to a 1% rate change. Mostly cosmetic for short-dated index options." /></span>
            <span class="kv-v tf-cell">{pctFmt((_mergedGreeks ?? strategy?.aggregate_greeks)?.delta)}</span>
            <span class="kv-v tf-cell">{pctFmt((_mergedGreeks ?? strategy?.aggregate_greeks)?.gamma)}</span>
            <span class="kv-v tf-cell {(_mergedGreeks ?? strategy?.aggregate_greeks)?.theta < 0 ? 'kv-neg' : 'kv-pos'}">{pctFmt((_mergedGreeks ?? strategy?.aggregate_greeks)?.theta)}</span>
            <span class="kv-v tf-cell {(_mergedGreeks ?? strategy?.aggregate_greeks)?.vega < 0 ? 'kv-neg' : 'kv-pos'}">{pctFmt((_mergedGreeks ?? strategy?.aggregate_greeks)?.vega)}</span>
            <span class="kv-v tf-cell">{pctFmt((_mergedGreeks ?? strategy?.aggregate_greeks)?.rho)}</span>
          </div>
        </div>

        <div class="algo-status-card cmd-surface p-3 opt-block" data-status="inactive">
          <CardHeader title="Risk &amp; expected value" showControls={false} detectOverflow={false}>
            {#snippet left()}
              <InfoHint popup id="sum-hint-risk-note"
                panel title="Risk &amp; expected value" text={'Aggregate risk + expected value across all legs. Probability-weighted outcomes integrated against the lognormal pdf of the underlying using a qty-weighted IV proxy. POP × magnitudes captures the asymmetry that POP alone misses.'} />
            {/snippet}
            <!-- Empty middle snippet — see the matching comment on the
                 Greeks CardHeader above for why this is the real,
                 existing divider convention (CardHeader's `.ch-sep`). -->
            {#snippet middle()}{/snippet}
          </CardHeader>
          <!-- Each `.kv-pair` is `display: contents` so its own label +
               value cells fall directly into the grid as one row — one
               metric per row, 6 rows (5 when EV/cost's `{#if}` guard below
               hides it). The 6 `.kv-risk-colhdr` spans below are the
               header cells for 3 metric|value pairs, laid out
               responsively: 2 pairs per row (4 tracks) below 1180px, all 3
               pairs in one row (6 tracks) at ≥1180px — the same breakpoint
               the Payoff+Legs row already uses elsewhere in this file. No
               explicit `grid-row` is needed: with the headers placed
               before the first `.kv-pair` in markup order, the browser's
               default row-major auto-placement fills row 1 with the 6
               header cells and lets the `.kv-pair`s (each `display:
               contents`) flow into the rows below. A flex-pair or
               `repeat(auto-fit, ...)` redesign was considered and
               rejected — both would have given up the `minmax(max-content,
               1fr)` overflow-safety invariant (a long value, e.g. 3
               breakevens, must force the grid to scroll, never silently
               clip — see the overflow-x:auto comment below). -->
          <div class="opt-kv opt-kv-risk algo-grid-chrome">
            <span class="kv-risk-colhdr" role="columnheader">Metric</span>
            <span class="kv-risk-colhdr" role="columnheader">Value</span>
            <span class="kv-risk-colhdr" role="columnheader">Metric</span>
            <span class="kv-risk-colhdr" role="columnheader">Value</span>
            <span class="kv-risk-colhdr" role="columnheader">Metric</span>
            <span class="kv-risk-colhdr" role="columnheader">Value</span>
            <div class="kv-pair">
              <span class="kv-k kv-k-greek" bind:this={_sumHintAnchor.rr} role="button" tabindex="0"
                    aria-expanded={_sumHintOpen.rr}
                    onclick={() => { _sumHintOpen.rr = !_sumHintOpen.rr; }}
                    onkeydown={(e) => _sumHintKeydown(e, () => _sumHintOpen.rr = !_sumHintOpen.rr)}>R:R
                <InfoHint popup hideButton id="sum-hint-rr" anchor={_sumHintAnchor.rr} bind:open={_sumHintOpen.rr}
                  panel title="R:R" text={'<b>Risk-to-reward</b> = max_profit / |max_loss|. "1 : 0.5" = risk ₹100 to make ₹50. "1 : 3" = risk ₹100 to make ₹300. <b>—</b> when one side is unbounded.'} /></span>
              <span class="kv-v">{_rrRatio == null ? '—' : `1 : ${pctFmt(_rrRatio)}`}</span>
            </div>
            <!-- Risk-of-ruin: |max_loss| / |net_cost|. How many times the
                 strategy's premium budget is consumed by a single
                 max-loss event. 1× = one max loss wipes the trade's cost
                 basis exactly; >1× = one max loss costs more than the
                 premium paid (sized too aggressively). CBOE Education +
                 every options primer surfaces this alongside R:R. —
                 when net cost is ~0 (free debit/credit) or max_loss is
                 unbounded. Wrapped in {#if} so the {@const} satisfies
                 Svelte's "immediate-child" rule. -->
            <div class="kv-pair">
              <span class="kv-k kv-k-greek" bind:this={_sumHintAnchor.ror} role="button" tabindex="0"
                    aria-expanded={_sumHintOpen.ror}
                    onclick={() => { _sumHintOpen.ror = !_sumHintOpen.ror; }}
                    onkeydown={(e) => _sumHintKeydown(e, () => _sumHintOpen.ror = !_sumHintOpen.ror)}>Risk-of-ruin
                <InfoHint popup hideButton id="sum-hint-ror" anchor={_sumHintAnchor.ror} bind:open={_sumHintOpen.ror}
                  panel title="Risk-of-ruin" text={'<b>Risk-of-ruin</b> = |max_loss| / |net_cost|. How many times the strategy\'s premium budget is consumed by a single max-loss event. <b>1.0×</b> means a single retest of max loss wipes the trade\'s cost basis exactly. <b>&gt;1×</b> means one max loss costs more than the premium paid — strategy is sized too aggressively. <b>—</b> when net cost is ~0 (free) or max loss is unbounded.'} /></span>
              <span class="kv-v">{_ror == null ? '—' : `${_ror.toFixed(2)}×`}</span>
            </div>
            <div class="kv-pair">
              <span class="kv-k kv-k-greek" bind:this={_sumHintAnchor.breakevens} role="button" tabindex="0"
                    aria-expanded={_sumHintOpen.breakevens}
                    onclick={() => { _sumHintOpen.breakevens = !_sumHintOpen.breakevens; }}
                    onkeydown={(e) => _sumHintKeydown(e, () => _sumHintOpen.breakevens = !_sumHintOpen.breakevens)}>Breakevens
                <InfoHint popup hideButton id="sum-hint-breakevens" anchor={_sumHintAnchor.breakevens} bind:open={_sumHintOpen.breakevens}
                  panel title="Breakevens" text={'<b>Breakevens</b> — spot prices at expiry where the strategy\'s P&L crosses zero. Iron condors and butterflies have 2; verticals have 1; fully ITM/OTM 0.'} /></span>
              <span class="kv-v">
                {#if ((_mergedRisk?.breakevens ?? strategy?.risk?.breakevens) ?? []).length}
                  {((_mergedRisk?.breakevens ?? strategy?.risk?.breakevens) ?? []).map(/** @param {number} b */ (b) => priceFmt(b)).join(' / ')}
                {:else}—{/if}
              </span>
            </div>
            <div class="kv-pair">
              <span class="kv-k kv-k-greek" bind:this={_sumHintAnchor.pop} role="button" tabindex="0"
                    aria-expanded={_sumHintOpen.pop}
                    onclick={() => { _sumHintOpen.pop = !_sumHintOpen.pop; }}
                    onkeydown={(e) => _sumHintKeydown(e, () => _sumHintOpen.pop = !_sumHintOpen.pop)}>POP
                <InfoHint popup hideButton id="sum-hint-pop" anchor={_sumHintAnchor.pop} bind:open={_sumHintOpen.pop}
                  panel title="POP" text={'<b>Probability of profit</b> at expiry — sum of lognormal mass over every contiguous profitable region of the payoff curve. For range strategies (iron condors), this measures "P(spot ends inside the wings)".'} /></span>
              <span class="kv-v tf-cell {(_mergedPop ?? strategy?.risk?.pop) > 0.6 ? 'kv-pos' : (_mergedPop ?? strategy?.risk?.pop) < 0.4 ? 'kv-neg' : ''}">{fmtPct(_mergedPop ?? strategy?.risk?.pop)}</span>
            </div>
            <div class="kv-pair">
              <span class="kv-k kv-k-greek" bind:this={_sumHintAnchor.ev} role="button" tabindex="0"
                    aria-expanded={_sumHintOpen.ev}
                    onclick={() => { _sumHintOpen.ev = !_sumHintOpen.ev; }}
                    onkeydown={(e) => _sumHintKeydown(e, () => _sumHintOpen.ev = !_sumHintOpen.ev)}>EV
                <InfoHint popup hideButton id="sum-hint-ev" anchor={_sumHintAnchor.ev} bind:open={_sumHintOpen.ev}
                  panel title="EV" text={'<b>Expected value</b> — POP × win-magnitude − (1−POP) × loss-magnitude, integrated against the lognormal pdf of the underlying. Positive EV = edge in expectation; negative EV = no edge, even if POP is high.'} /></span>
              <span class="kv-v tf-cell {(_mergedEv ?? strategy?.risk?.ev) > 0 ? 'kv-pos' : (_mergedEv ?? strategy?.risk?.ev) < 0 ? 'kv-neg' : ''}">{fmtMoney(_mergedEv ?? strategy?.risk?.ev)}</span>
            </div>
            {#if strategy?.risk?.ev_pct != null}
              <div class="kv-pair">
                <span class="kv-k kv-k-greek" bind:this={_sumHintAnchor.evCost} role="button" tabindex="0"
                      aria-expanded={_sumHintOpen.evCost}
                      onclick={() => { _sumHintOpen.evCost = !_sumHintOpen.evCost; }}
                      onkeydown={(e) => _sumHintKeydown(e, () => _sumHintOpen.evCost = !_sumHintOpen.evCost)}>EV / cost
                  <InfoHint popup hideButton id="sum-hint-ev-cost" anchor={_sumHintAnchor.evCost} bind:open={_sumHintOpen.evCost}
                    panel title="EV / cost" text={'<b>EV / cost</b> — EV as a percentage of |net cost|. Return-on-capital expectation. +5 % = "on average, my outlay returns 5 % of itself per cycle".'} /></span>
                <span class="kv-v tf-cell {(_mergedEvPct ?? strategy?.risk?.ev_pct) > 0 ? 'kv-pos' : (_mergedEvPct ?? strategy?.risk?.ev_pct) < 0 ? 'kv-neg' : ''}">
                  {pctFmt(_mergedEvPct ?? strategy?.risk?.ev_pct)}%
                </span>
              </div>
            {/if}
          </div>
        </div>
</aside>

<style>
  /* Default: legacy stacked aside (column of cards). Used when the
     side panel sat next to the chart. */
  .opt-side {
    display: flex;
    flex-direction: column;
    gap: 0.5rem;
  }
  /* Row variant: the three cards (Aggregate / Greeks / Risk) sit
     side by side under the candidates panel. Each card grows
     proportionally; on narrower viewports the row wraps to a column. */
  .opt-side-row {
    display: grid;
    grid-template-columns: repeat(auto-fit, minmax(220px, 1fr));
    gap: 0.6rem;
    margin-bottom: 0.6rem;
  }
  /* Greeks/Risk now wrap in the same `algo-status-card cmd-surface p-3`
     + <CardHeader> pattern Snapshot/Payoff/Legs use (2026-11-03,
     operator: "greeks and risk grid labels are in different color than
     snapshot label ... enclose these two in additional container like
     snapshot") — that outer card already supplies background/border/
     radius/padding, so `.opt-block` carries NO background/border/
     padding of its own any more. The earlier version did (plus its own
     `.opt-block-h` title bar, now deleted — its only consumers were
     replaced by CardHeader's own `title` prop), which stacked the
     card's padding on top of this div's own padding: exactly the
     "whitespace is not consistent across grids" complaint from the
     same request.

     `gap: 0.5rem` below was STILL a residual of that old layout — it
     sits between this div's only two flex children, CardHeader and the
     `.opt-kv` row, so it is literally the CardHeader-to-content gap.
     Measured live (Playwright, getBoundingClientRect): Payoff/Legs/
     Snapshot all measure exactly 0px here (their content's own
     `.algo-grid-chrome`-family wrapper sets `margin-top: 0` deliberately
     so the header's bottom border and the grid's own top border read as
     ONE line — see `.byund-scroll`/`.cand-scroll` comments above). Greeks/
     Risk measured 8px (this `gap: 0.5rem`) — the exact "wasted/
     inconsistent space" the operator flagged, just one CSS property
     downstream of the already-fixed outer-padding stack. Zeroed to match
     the Legs/Snapshot reference exactly. `.opt-kv`'s own internal
     row-gap/column-gap (0.3rem/0.7rem, between kv-pairs) is untouched —
     only the header→content seam changes. */
  .opt-block {
    display: flex;
    flex-direction: column;
    gap: 0;
    min-width: 0;
  }
  .opt-block.algo-status-card {
    padding: 0.375rem;
  }
  /* Greeks/Risk title's left-border bar reads as "missing" next to
     Snapshot's — it is NOT missing; confirmed by direct measurement
     (getComputedStyle):
     `.algo-label-decor`'s `border-left: 3px solid currentColor` and its
     white color are byte-identical on both. The only real difference is
     HEIGHT: Snapshot's CardHeader has `showControls` (the default,
     true), whose button row inflates `.card-header` to 23.4px;
     Greeks/Risk pass `showControls={false}` (nothing to control), so
     `.card-header` collapses to the bare title's own 15.4px line
     height — `.ch-left`'s `align-self: stretch` then only has that
     shorter box to stretch the border-left bar into, making it ~64% as
     tall and visually read as "thinner/absent" at a glance even though
     it is the same color and width. Fixed with an explicit min-height
     matching Snapshot's own measured value, scoped to just these two
     CardHeaders (not a global CardHeader change) via `:global()` to
     reach the child component's internal `.card-header` class. */
  .opt-block :global(.card-header) {
    min-height: 1.4625rem;
  }
  /* kv-pairs flow TWO per row, with label and value SIDE BY SIDE
     within each pair: "Underlying  CRUDE OIL", "Spot  ₹9000". Two
     pairs per row keeps the cards compact; labels and values
     align flush-left / flush-right so the eye scans cleanly across
     pairs. */
  .opt-kv {
    display: grid;
    grid-template-columns: 1fr 1fr;
    column-gap: 0.7rem;
    row-gap: 0.3rem;
    font-family: monospace;
  }
  .kv-pair {
    display: flex;
    align-items: baseline;
    gap: 0.45rem;
    min-width: 0;
  }
  .kv-k {
    color: var(--text-muted);
    display: inline-flex;
    align-items: center;
    gap: 0.25rem;
    font-size: var(--fs-sm);
    flex: 0 0 auto;
    flex-wrap: nowrap;
    cursor: pointer;
  }
  /* Fallback label treatment: dashed underline signals "tap for
     explanation" — only applies to a `.kv-k` with no `.kv-k-greek`
     companion class. The Risk & EV card's 6 labels (R:R, Risk-of-ruin,
     Breakevens, POP, EV, EV/cost) now carry `.kv-k-greek` too, same as
     the 5 Greek labels, so none of the 11 Strategy-Summary kv-pair
     labels hit this rule any more. Left in place as the general
     fallback for any future `.kv-k` that doesn't opt into the
     bigger/bolder treatment. */
  .kv-k:not(.kv-k-greek) {
    border-bottom: 1px dashed rgba(148,163,184,0.3);
    display: inline-flex;
    align-items: center;
  }
  .kv-v {
    color: var(--algo-slate);
    font-size: var(--fs-lg);
    font-weight: 600;
    /* Left-aligned by default — label-value pairs, not a numeric-grid
       column. Right-flushing broke this app's "left-align unless
       header/card-button-group" convention AND was inconsistent with
       the Greeks card's own (correct) left-aligned .kv-v override. */
    overflow: hidden;
    text-overflow: ellipsis;
    white-space: nowrap;
  }
  /* Greek symbols — clean, slightly heavier than other labels but
     not oversize. The visual identity of each Greek pair without
     overpowering the value next to it. This used to set
     `color: var(--algo-slate)`, the EXACT same token `.kv-v` uses for
     the value text (both resolve to #ffffff), so a label and its value
     were visually indistinguishable by color, only by weight/size. No
     color override here now — `.kv-k`'s own `color: var(--text-muted)`
     (the correct, already-semantic "label" token) applies instead, same
     as every other non-Greek label. */
  .kv-k-greek {
    font-size: var(--fs-lg);
    font-weight: 700;
  }
  /* Greeks card — a true header-row + value-row grid instead of 5
     independent label+value flex pairs. `repeat(5, minmax(max-content,
     1fr))` gives each of the 5 Greeks its own column track, sized no
     narrower than its own widest content (header symbol OR value,
     whichever is wider) but free to grow to fill extra width — never
     shrinks below content, so a value can never get ellipsized by its
     own `.kv-v` `overflow: hidden` base rule fighting a `1fr` track for
     space. With no `grid-row` assigned, the browser's default row-major
     auto-placement fills row 1 with the first 5 children (the `.kv-k`
     headers, in markup order) and row 2 with the next 5 (the `.kv-v`
     values, in the SAME order) — each value lands in the same column
     track as its own header, so it's visually aligned underneath it
     for free, no explicit `grid-row`/`grid-column` bookkeeping needed.
     The 5 header cells and 5 value cells get real grid-header
     decoration matching this app's other grids (`.cand-headrow`,
     `.byund-headrow`): `.opt-kv-greeks .kv-k-greek` gets the full-width
     header-cell treatment (background/border-bottom via the shared
     `--grid-header-*` tokens), and `.opt-kv-greeks .kv-v` gets a
     matching full-width value-cell treatment (padding + a fainter
     bottom border) — both scoped to this grid only, so the shared base
     `.kv-k-greek` rule (also used by Risk & EV's labels) is untouched. */
  .opt-kv-greeks {
    display: grid;
    grid-template-columns: repeat(5, minmax(max-content, 1fr));
    column-gap: 0.55rem;
    row-gap: 0.3rem;
    /* Mobile (<600px): 5 real columns can't all fit a 320-375px card.
       Rather than wrap/reflow (which would break the header-row/
       value-row 2-row shape this restructure exists to create),
       scroll horizontally instead — `overflow-x: auto` is a no-op at
       desktop widths where the row already fits, and lets every Greek
       stay reachable (not clipped/hidden) at a phone viewport by
       scrolling, never by shrinking a column below its content. */
    overflow-x: auto;
    min-width: 0;
    /* `.opt-block` is a column flex (header + this grid), and the
       3-card `.opt-side-row` stretches every card to the tallest
       sibling's height, so Greeks/Risk's own short content would
       otherwise leave all its slack space below itself: the
       header-to-content gap is deliberately zero (see the padding/
       header comments above), so the rows would sit flush against the
       header with nothing pushing them down. `flex: 1` lets this grid
       claim the column's remaining height; `align-content: center`
       then centers its two rows (as a block) within that taller box.
       The grid's own TOP edge is unaffected (flex children stack with
       no gap — see `.opt-block`'s `gap: 0` — so growth happens below,
       not above), so the existing zero-gap header-to-content
       measurement (derivatives_card_spacing_consistency.spec.js) stays
       correct. */
    flex: 1;
    align-content: center;
    /* Outer grid-chrome border (2026-11-26 addendum) — `.algo-grid-chrome`
       (app.css) is the SAME class `.byund-scroll`/`.cand-scroll` carry for
       Snapshot/Legs' own grid-wrapper border; applied directly here per
       that class's own doc comment ("OR directly on the scroll/overflow
       wrapper when it IS the outermost frame"), since this grid has no
       separate scroll-wrapper div of its own. `border-top: none` +
       `margin-top: 0` mirror `.byund-scroll`'s own override so the
       CardHeader's existing bottom border (`--ch-border-bottom`, set
       globally for every CardHeader) and this grid's own top edge read as
       ONE continuous line instead of a doubled seam — same "single-line
       header/grid boundary" technique as Snapshot. The border spans this
       element's full stretched height (it's the `flex: 1` box absorbing
       `.opt-side-row`'s shared sibling height), with the two content rows
       centered inside via `align-content: center` above — a deliberate
       consequence of these two cards sitting in a stretched side-by-side
       row, unlike Snapshot/Legs' own naturally-content-sized wrappers. */
    border-top: none;
    margin-top: 0;
  }
  /* Real grid-header decoration for the 5 Greek header cells, matching
     `.cand-headrow`/`.byund-headrow`'s own treatment elsewhere in this
     file — header rows in this file carry background + border-bottom
     only, never a vertical divider (that would fragment one
     continuous header bar into separate boxed cells; see the removed
     2026-11-25 box-shadow additions, reverted 2026-11-26). Scoped to
     `.opt-kv-greeks .kv-k-greek` only — the shared base `.kv-k-greek`
     rule (also used by Risk & EV's 6 labels) is untouched, so this
     does not affect those. The background bleeds outward by half the
     column-gap via a negative margin (compensated by equal extra
     padding so the visible glyph position doesn't move) — the
     standard gapless-background-across-a-grid-gap technique, needed
     because this grid paints its background per-cell with a real
     `column-gap` between cells (0.55rem, see `.opt-kv-greeks` above) —
     without it, the row would read as 5 disconnected color blocks
     instead of one continuous band. `:first-child`/`:nth-child(5)`
     (not `:last-child` — the grid's actual last child is a `.kv-v`
     value cell, not this 5th header, since the 5 headers + 5 values
     are flat siblings under row-major auto-placement, see
     `.opt-kv-greeks`'s own comment above) stop the bleed at this
     card's own left/right edges. Δ Γ Θ 𝒱 ρ stay legible at the
     smaller `--grid-header-font-size` (0.65rem vs the base rule's
     0.72rem) — no deviation from the shared token is needed. */
  .opt-kv-greeks .kv-k-greek {
    display: flex;
    align-items: center;
    /* No explicit `width` — load-bearing for the bleed below. A grid
       item with an EXPLICIT width resolves that percentage against the
       track's own width regardless of margin, so a negative margin
       only TRANSLATES the box sideways (shifting both edges together)
       instead of expanding it — verified empirically (a translated box
       cancels out between adjacent cells, leaving the full column-gap
       visible as a seam on every pair except the very first). Leaving
       width unset lets the default grid `stretch` alignment size the
       box to (track width − margin-left − margin-right), which DOES
       expand symmetrically for a negative margin — the behavior this
       bleed technique actually depends on. Do not re-add `width: 100%`
       here. */
    box-sizing: border-box;
    min-height: var(--grid-row-height);
    background: var(--grid-header-bg);
    border-bottom: 1px solid var(--algo-amber-border-soft);
    font-size: var(--grid-header-font-size);
    font-weight: var(--grid-header-font-weight);
    letter-spacing: var(--grid-header-letter-spacing);
    text-transform: uppercase;
    color: var(--text-muted);
    margin: 0 calc(0.55rem / -2);
    /* Left-inset SSOT (2026-11-25, app.css --grid-pad-left) — ONLY the
       `0.2rem` term is swapped for the shared var; the `+ 0.55rem/2`
       compensation stays untouched on both sides. That compensation
       cancels this cell's own bleed margin above, so the cell's real
       NET inset from the grid track (not from this box's own bled
       edge) is what the var controls. Flattening the whole value to a
       bare `var(--grid-pad-left)` would drop that compensation and
       shift every header 2-5 ~4.4px left of the value row beneath it. */
    padding: 0.1rem calc(0.2rem + 0.55rem / 2) 0.15rem calc(var(--grid-pad-left) + 0.55rem / 2);
  }
  .opt-kv-greeks .kv-k-greek:first-child {
    margin-left: 0;
    padding-left: var(--grid-pad-left);
  }
  .opt-kv-greeks .kv-k-greek:nth-child(5) {
    margin-right: 0;
    padding-right: 0.2rem;
  }
  .opt-kv-greeks .kv-v {
    font-size: var(--fs-md);
    text-align: left;
    /* `.kv-v` is plain `display: block` (base rule
       above), so when the grid row's cross-axis stretches this cell
       taller than the value's own line-height (to match the Greek
       SYMBOL's own larger font-size/line-height in `.kv-k-greek`,
       e.g. 17.28px vs this cell's natural 15.6px), the text does not
       re-center within that extra box height — confirmed visually,
       the value sat visibly lower than its label. `.kv-k` already
       solves the identical problem for itself via `inline-flex` +
       `align-items: center` (see the base `.kv-k` rule); doing the
       same here is the matching fix, scoped to Greeks only (the
       shared base `.kv-v` rule is used elsewhere in this file and is
       deliberately left untouched). */
    display: inline-flex;
    align-items: center;
    /* Match the header cells' full-width treatment above so the value
       row reads as a real grid-value row, not a
       shrink-wrapped flex pair. A fainter bottom border than the
       header's (`--algo-amber-border-soft`) separates the value row
       from whatever sits below it without competing visually with the
       header's own border. */
    width: 100%;
    box-sizing: border-box;
    /* Left-inset SSOT (2026-11-25) — only the left component changes;
       right stays the pre-existing 0.35rem. */
    padding: 0.15rem 0.35rem 0.15rem var(--grid-pad-left);
    border-bottom: 1px solid var(--grid-cell-divider);
    /* Vertical divider (2026-11-25; alpha corrected 2026-11-26) — this
       cell has no bleed margin (it's `width: 100%` with no negative
       margin, unlike the header cells above), so a plain `-1px` offset
       paints exactly at the grid track's own right edge — the same
       x-position the header's own compensated offset lands at.
       `var(--sep-color)` (var(--slate-10)) is the SAME subtle
       whisper-hairline token `.byund-row > span`/`.cand-row > span` use
       for their own ordinary per-cell dividers (see those rules'
       comments) — the stronger 0.40 literal this used before is
       reserved in both of those grids for ONE special edge only (the
       label/account column boundary — `.byund-und`/`.cand-sym-acct`),
       not for an ordinary value-to-value divider like this one. */
    box-shadow: inset -1px 0 0 0 var(--sep-color);
  }
  /* Last column (rho's value) — no divider after it. `:nth-child(5n)`
     matches child 5 (the rho HEADER, not a `.kv-v`, so the compound
     selector below filters it out) and child 10 (rho's VALUE, the
     actual last of 10 flat children: 5 headers then 5 values, see the
     comment above `.opt-kv-greeks`). */
  .opt-kv-greeks .kv-v:nth-child(5n) {
    box-shadow: none;
  }
  /* Risk & expected value card — a responsive grid of 3 metric|value
     pairs: 2 pairs per row (4 tracks), with a real header row, below
     1180px; all 3 pairs in one row (6 tracks) at ≥1180px — the exact
     same breakpoint the Payoff+Legs row already uses elsewhere in this
     file (see `.opt-payoff-legs-row`'s own `@media (min-width:
     1180px)` block, reused rather than inventing a new number).
     `.kv-pair` stays `display: contents` at all widths, so each pair's
     own label + value cells fall straight into the grid's columns; 6
     `.kv-pair`s (5 when the `{#if strategy?.risk?.ev_pct != null}`
     guard around the EV/cost pair, further down in the markup, hides
     it — the `{#if}` drops that whole pair, not just its text, so
     there is never a blank trailing row) auto-flow into rows below the
     header. A flex-pair redesign, or `repeat(auto-fit, minmax(...))`,
     was considered and rejected for the same reason `.opt-kv-greeks`
     already rejected `auto-fit` above: either would give up the
     `minmax(max-content, 1fr)` overflow-safety invariant — a long
     value (3+ breakevens) must force the grid to scroll horizontally,
     never silently clip. `repeat(3, max-content minmax(max-content,
     1fr))` at the wide breakpoint keeps that invariant per pair. */
  .opt-kv-risk {
    display: grid;
    grid-template-columns: max-content minmax(max-content, 1fr) max-content minmax(max-content, 1fr);
    column-gap: 0.6rem;
    row-gap: 0.3rem;
    /* Same defensive overflow handling as `.opt-kv-greeks` above — the
       value column's `minmax(max-content, ...)` floor means it can
       never shrink below its own content (no silent ellipsis-clipping),
       so a worst-case long value (e.g. 3+ breakevens on an exotic
       multi-leg strategy — verified live at a forced-overflow 320px
       case) can legitimately be wider than the card. Without this, the
       app-wide body overflow-x:clip backstop would cut the
       overflow off entirely with no way to reach it; `overflow-x: auto`
       here keeps it reachable via horizontal scroll instead, same
       contract as Greeks. A no-op at normal content widths (confirmed:
       a realistic 2-breakeven value fits this card with no scrollbar
       at 320px). */
    overflow-x: auto;
    min-width: 0;
    /* Same fix as `.opt-kv-greeks` above, same reason (this card's own
       content otherwise sits flush against the zero-gap header with
       all its slack collapsed below it). Centers the full block of 6
       (or 5) stacked rows. */
    flex: 1;
    align-content: center;
    /* Outer grid-chrome border + single-line seam (2026-11-26 addendum) —
       same `.algo-grid-chrome` reuse + `border-top:none`/`margin-top:0`
       override as `.opt-kv-greeks` above. See that rule's comment for
       the full rationale. */
    border-top: none;
    margin-top: 0;
  }
  /* Widen to 6 tracks (3 metric|value pairs in one row) at the same
     ≥1180px breakpoint the Payoff+Legs row uses. */
  @media (min-width: 1180px) {
    .opt-kv-risk {
      grid-template-columns: repeat(3, max-content minmax(max-content, 1fr));
    }
  }
  .opt-kv-risk .kv-pair {
    display: contents;
  }
  /* Same per-cell fix as `.opt-kv-greeks .kv-v` above, same reason
     (plain `display: block` text doesn't re-center when the grid row
     stretches this cell taller than the value's own line-height to
     match its label's). Unconditional — applies at every viewport. */
  .opt-kv-risk .kv-v {
    display: inline-flex;
    align-items: center;
    text-align: left;
    /* Left-inset SSOT (2026-11-25, app.css --grid-pad-left) — this
       cell previously had NO left padding at all (flush with its own
       track's left edge), unlike every other grid's data cell. */
    padding-left: var(--grid-pad-left);
    /* Vertical divider — this cell carries no bleed margin (unlike
       `.kv-risk-colhdr` below), so a plain `-1px` offset paints
       exactly at the grid track's own right edge. Excluded from the
       true "last column" cell only, per breakpoint, below.
       `var(--sep-color)` (alpha corrected 2026-11-26) — see the
       matching comment on `.opt-kv-greeks .kv-v` above; this is an
       ordinary value-to-value divider, not the special label-column
       edge `.byund-und`/`.cand-sym-acct` reserve the stronger 0.40 for. */
    box-shadow: inset -1px 0 0 0 var(--sep-color);
  }
  /* `.kv-k` (the Metric label cell) gets the identical left-inset +
     divider treatment as `.kv-v` above. Unlike `.kv-v`, `.kv-k` never
     lands in the grid's own last column at either breakpoint — a
     metric|value pair always contributes (label, value) in that
     fixed order, and the grid's last column is always a value column
     — so `.kv-k` needs no "last column" exclusion. */
  .opt-kv-risk .kv-k {
    padding-left: var(--grid-pad-left);
    box-shadow: inset -1px 0 0 0 var(--sep-color);
  }
  /* Last-column exclusion, below 1180px (2 pairs/row, 4 tracks) — the
     grid's DOM order is fixed regardless of breakpoint (6 header
     spans, then each pair's [.kv-k, .kv-v] in sequence), so the "last
     visible column" set is expressed as a literal nth-child formula
     anchored on that fixed order, not on a recomputed pair/column
     index. Below 1180px, column 4 (the even-indexed pair's `.kv-v`)
     is the true last column — its members are children 10, 14, 18 of
     `.opt-kv-risk` (`:nth-child(4n+2)`; the formula also matches
     children 2/6, the "Value" headers, but those are `.kv-risk-colhdr`
     elements, not `.kv-v`, so the compound selector filters them out
     for free). When the EV/cost pair is hidden (5 pairs, not 6),
     child 18 doesn't exist and child 16 (EV's own `.kv-v`, genuinely
     the LAST DOM child in that case) is left WITHOUT this exclusion —
     a deliberate, accepted cosmetic residual: a short divider segment
     sits next to the row's own empty (pair-less) cells 3/4 at that
     breakpoint. Not worth the added complexity of a pair-count-aware
     override for a cosmetic edge case the operator didn't flag. */
  .opt-kv-risk .kv-v:nth-child(4n+2) {
    box-shadow: none;
  }
  @media (min-width: 1180px) {
    /* At >=1180px (3 pairs/row, 6 tracks) the column mapping changes
       completely — re-ON the cells excluded above that are now
       internal boundaries (children 10, 14: columns 4 and 2 of the
       wide layout), then re-exclude only the NEW true-last column
       (column 6, children 12, 18 via `:nth-child(6n)`). */
    .opt-kv-risk .kv-v:nth-child(4n+2) {
      box-shadow: inset -1px 0 0 0 var(--sep-color);
    }
    .opt-kv-risk .kv-v:nth-child(6n) {
      box-shadow: none;
    }
  }
  /* The header row (`.kv-risk-colhdr`, 6 spans, 3 Metric|Value pairs,
     see the markup comment above `.opt-kv-risk`'s markup). Below
     1180px only 2 of the 3 pairs are visible per row, so
     only the first 4 header cells (pairs 1-2) should show; the 3rd
     pair's own 2 header cells (`:nth-child(5)`/`:nth-child(6)`) hide
     below that breakpoint and reveal at ≥1180px, matching the grid's
     own 4-track/6-track split above exactly. */
  .opt-kv-risk .kv-risk-colhdr:nth-child(5),
  .opt-kv-risk .kv-risk-colhdr:nth-child(6) {
    display: none;
  }
  @media (min-width: 1180px) {
    .opt-kv-risk .kv-risk-colhdr:nth-child(5),
    .opt-kv-risk .kv-risk-colhdr:nth-child(6) {
      display: flex;
    }
  }
  /* This header cell carries the shared `--grid-header-*` font tokens,
     a `min-height` matching `.cand-headrow`/`.opt-kv-greeks
     .kv-k-greek`'s shared token, canonical padding, and a
     half-column-gap background bleed — same defect/fix class as
     Greeks above, needed because this grid also paints its background
     per-cell with a real `column-gap` (0.6rem, see `.opt-kv-risk`
     above) between cells. No vertical divider on this row — header
     rows in this file (`.cand-headrow`, `.byund-headrow`) never carry
     one, only background + border-bottom (see the removed 2026-11-25
     box-shadow additions, reverted 2026-11-26 — they fragmented the
     header into separate boxed cells instead of one continuous bar).
     The "last visible cell" in this bleed differs by breakpoint —
     below 1180px only header cells 1-4 are visible (5/6 are
     `display:none`, see the rule above), so `:nth-child(4)` is the
     true last cell there; at >=1180px cells 5/6 become visible too
     and `:nth-child(6)` becomes the true last cell instead (same
     breakpoint the `display:none` rule above already uses).
     `:first-child` is unaffected by the breakpoint (child 1 is always
     the first visible header), so it needs no media query. A bare
     `:last-child` never matches any of these 6 spans at either width
     — the grid's actual last children are the final `.kv-pair`'s two
     flattened cells, same reasoning as the Greeks comment above. */
  .opt-kv-risk .kv-risk-colhdr {
    display: flex;
    align-items: center;
    /* No explicit `width` — same reason as `.opt-kv-greeks .kv-k-greek`
       above. Do not re-add `width: 100%` here; see that comment for
       the full explanation of why it breaks this bleed technique. */
    box-sizing: border-box;
    min-height: var(--grid-row-height);
    background: var(--grid-header-bg);
    border-bottom: 1px solid var(--algo-amber-border-soft);
    font-size: var(--grid-header-font-size);
    font-weight: var(--grid-header-font-weight);
    letter-spacing: var(--grid-header-letter-spacing);
    text-transform: uppercase;
    color: var(--text-muted);
    margin: 0 calc(0.6rem / -2);
    /* Left-inset SSOT (2026-11-25, app.css --grid-pad-left) — ONLY
       the `0.2rem` term is swapped for the shared var; the `+
       0.6rem/2` compensation (cancelling this cell's own bleed
       margin, same technique as `.opt-kv-greeks .kv-k-greek` above)
       stays untouched. See that rule's comment for why flattening the
       whole value would break the bleed. */
    padding: 0.1rem calc(0.2rem + 0.6rem / 2) 0.15rem calc(var(--grid-pad-left) + 0.6rem / 2);
  }
  .opt-kv-risk .kv-risk-colhdr:first-child {
    margin-left: 0;
    padding-left: var(--grid-pad-left);
  }
  .opt-kv-risk .kv-risk-colhdr:nth-child(4) {
    margin-right: 0;
    padding-right: 0.2rem;
  }
  @media (min-width: 1180px) {
    /* nth-child(4) is now a middle cell (pairs 1-2 of 3 share row 1) —
       restore its normal bleed-margin/padding instead of the "last
       cell" treatment applied by default above. */
    .opt-kv-risk .kv-risk-colhdr:nth-child(4) {
      margin-right: calc(0.6rem / -2);
      padding-right: calc(0.2rem + 0.6rem / 2);
    }
    /* nth-child(6) is now visible (see the display:none rule above) and
       is the true last header cell at this width. */
    .opt-kv-risk .kv-risk-colhdr:nth-child(6) {
      margin-right: 0;
      padding-right: 0.2rem;
    }
  }
  /* Alternating visual-row background (2026-11-27, operator: "like
     the Snapshot grid") — mirrors `.byund-row:nth-of-type(odd) >
     span` above (identical token/fallback + alpha).
     Parity: `.byund-headrow` is a <div> sibling of `.byund-row`, and
     `:nth-of-type` counts same-TAG siblings regardless of class, so
     the header shifts the count by one — the FIRST real underlying
     row lands on an even div-of-type index and stays plain; the
     SECOND real row is the first one actually striped. This grid's
     own header cells are <span>s (`.kv-risk-colhdr`), not <div>s, so
     they never share a tag-based nth-of-type count with the 6
     `.kv-pair` <div>s — pair index 1-6 below maps directly onto
     document order with no header-shift correction needed. To keep
     the SAME real parity Snapshot produces (1st row plain, 2nd row
     struck), pairs 1-2 (narrow) / 1-3 (wide) — "RowA" — stay plain,
     and pairs 3-4 (narrow) / 4-6 (wide) — "RowB" — are the first
     striped group.
     `.kv-pair` is `display: contents` (no box of its own — see the
     markup comment above `.opt-kv-risk`'s own markup), so the fill
     paints each `.kv-k`/`.kv-v` CHILD cell directly — same reasoning
     as Snapshot's own (also `display: contents`) `.byund-row`.
     Unlike `.byund-grid` (flush columns, no gap), `.opt-kv-risk` has
     a real 0.6rem `column-gap` — a plain per-cell `background-color`
     alone would leave a visible gap between adjacent cells, the exact
     "fragmented boxed cells" look the operator rejected for the
     header treatment two years' worth of commits above (the reverted
     2026-11-25 box-shadow addition, see the `.kv-risk-colhdr` comment
     above). Each striped cell therefore ALSO carries one or two
     zero-blur, zero-spread box-shadow layers offset by half the
     column-gap (0.3rem) toward its row-neighbour(s), bleeding the
     stripe color across the gutter. box-shadow is a pure paint effect
     — it never affects layout geometry, `scrollWidth`, or any
     `getBoundingClientRect()` measurement, so this cannot disturb the
     column-alignment/overflow assertions in
     derivatives_greeks_risk_restructure.spec.js. The bleed is
     one-sided at the grid's own left/right edges: the first pair in a
     striped row never bleeds left (grid edge), the TRUE last column
     (the same cells the divider-exclusion rules above already
     identify via `:nth-child(4n+2)`/`:nth-child(6n)`) never bleeds
     right and carries no divider. Each striped cell's complete
     box-shadow (divider + bleed) is restated explicitly rather than
     relying on cascade order against those exclusion rules — the
     extra `.kv-pair:nth-of-type(N)` compound gives every selector
     below strictly higher specificity ((0,4,0) vs (0,3,0)) than those
     rules, so it always wins regardless of source order.
     Literal pair numbers, not an algebraic nth-of-type formula, since
     the markup caps at exactly 6 pairs — a third striped row never
     exists today. EV/cost (pair 6) is conditionally absent (`{#if}`
     guard, see the markup comment above); these selectors then simply
     never match — no error, no blank-row artifact, same "accepted
     cosmetic residual" precedent the divider-exclusion comment above
     already establishes for this exact 5-vs-6-pair case. */
  .opt-kv-risk {
    --risk-stripe: var(--ag-odd-row-background-color, var(--grid-row-alt-bg));
  }
  /* Narrow (default, <1180px, 2 pairs/row): RowB = pairs 3-4. */
  .opt-kv-risk .kv-pair:nth-of-type(3) > .kv-k,
  .opt-kv-risk .kv-pair:nth-of-type(3) > .kv-v,
  .opt-kv-risk .kv-pair:nth-of-type(4) > .kv-k,
  .opt-kv-risk .kv-pair:nth-of-type(4) > .kv-v {
    background-color: var(--risk-stripe);
  }
  .opt-kv-risk .kv-pair:nth-of-type(3) > .kv-k {
    /* First pair of the striped row — no left bleed (grid edge);
       always bleeds right into its own value cell. */
    box-shadow: inset -1px 0 0 0 var(--sep-color),
                0.3rem 0 0 0 var(--risk-stripe);
  }
  .opt-kv-risk .kv-pair:nth-of-type(3) > .kv-v {
    /* Internal column at narrow (not the true last column) — divider
       stays; bleeds both toward its own label and toward pair 4. */
    box-shadow: inset -1px 0 0 0 var(--sep-color),
                -0.3rem 0 0 0 var(--risk-stripe),
                0.3rem 0 0 0 var(--risk-stripe);
  }
  .opt-kv-risk .kv-pair:nth-of-type(4) > .kv-k {
    /* Internal column — bleeds both toward pair 3 and its own value. */
    box-shadow: inset -1px 0 0 0 var(--sep-color),
                -0.3rem 0 0 0 var(--risk-stripe),
                0.3rem 0 0 0 var(--risk-stripe);
  }
  .opt-kv-risk .kv-pair:nth-of-type(4) > .kv-v {
    /* Last pair of the striped row AND the grid's true last column at
       narrow (matches `:nth-child(4n+2)` above) — no divider, no
       right bleed (grid edge). */
    box-shadow: -0.3rem 0 0 0 var(--risk-stripe);
  }
  @media (min-width: 1180px) {
    /* Pair 3 rejoins RowA (unstriped) in the wide 3-pairs/row
       grouping — reset back to its plain divider-only state. */
    .opt-kv-risk .kv-pair:nth-of-type(3) > .kv-k,
    .opt-kv-risk .kv-pair:nth-of-type(3) > .kv-v {
      background-color: transparent;
      box-shadow: inset -1px 0 0 0 var(--sep-color);
    }
    /* Pair 4 is now the FIRST pair of RowB (wide) — its own bleed
       side flips from "internal" (narrow) to "row-start". */
    .opt-kv-risk .kv-pair:nth-of-type(4) > .kv-k {
      box-shadow: inset -1px 0 0 0 var(--sep-color),
                  0.3rem 0 0 0 var(--risk-stripe);
    }
    .opt-kv-risk .kv-pair:nth-of-type(4) > .kv-v {
      /* Internal column at wide (col 2 of 6, restored by the
         `:nth-child(4n+2)` re-on rule above) — divider stays, bleeds
         both toward its own label and toward pair 5. */
      box-shadow: inset -1px 0 0 0 var(--sep-color),
                  -0.3rem 0 0 0 var(--risk-stripe),
                  0.3rem 0 0 0 var(--risk-stripe);
    }
    /* RowB (wide) = pairs 4-6 — pairs 5 and 6 newly join the stripe. */
    .opt-kv-risk .kv-pair:nth-of-type(5) > .kv-k,
    .opt-kv-risk .kv-pair:nth-of-type(5) > .kv-v,
    .opt-kv-risk .kv-pair:nth-of-type(6) > .kv-k,
    .opt-kv-risk .kv-pair:nth-of-type(6) > .kv-v {
      background-color: var(--risk-stripe);
    }
    .opt-kv-risk .kv-pair:nth-of-type(5) > .kv-k {
      /* Middle pair of RowB — bleeds both ways. */
      box-shadow: inset -1px 0 0 0 var(--sep-color),
                  -0.3rem 0 0 0 var(--risk-stripe),
                  0.3rem 0 0 0 var(--risk-stripe);
    }
    .opt-kv-risk .kv-pair:nth-of-type(5) > .kv-v {
      box-shadow: inset -1px 0 0 0 var(--sep-color),
                  -0.3rem 0 0 0 var(--risk-stripe),
                  0.3rem 0 0 0 var(--risk-stripe);
    }
    .opt-kv-risk .kv-pair:nth-of-type(6) > .kv-k {
      /* Internal column (col 5 of 6) — bleeds both ways. */
      box-shadow: inset -1px 0 0 0 var(--sep-color),
                  -0.3rem 0 0 0 var(--risk-stripe),
                  0.3rem 0 0 0 var(--risk-stripe);
    }
    .opt-kv-risk .kv-pair:nth-of-type(6) > .kv-v {
      /* True last column at wide (col 6, matches `:nth-child(6n)`
         above) — no divider, no right bleed (grid edge). */
      box-shadow: -0.3rem 0 0 0 var(--risk-stripe);
    }
  }
  .kv-pos { color: var(--c-long); }
  .kv-neg { color: var(--c-short); }
</style>
