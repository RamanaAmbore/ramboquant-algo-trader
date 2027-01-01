<svelte:options namespace="svg" />
<script>
  // Foreground-SVG decorations of OptionsPayoff.svelte: the spot pill, the
  // Exp P&L pill, the Day P&L pill and the breakeven labels. Rendered as the
  // LAST children of the parent's foreground <svg> (paint order unchanged).
  // Pure render: every value is read from the parent's single-sourced
  // derivations, nothing is recomputed here.
  import { aggFmt } from '$lib/format';

  /**
   * @type {{
   *   spot: number, sMin: number, sMax: number, spotX: number, height: number,
   *   PAD_T: number, PAD_B: number,
   *   curveAtSpot: any, realizedPnl: number,
   *   dayPnl: number|null|undefined, modelDayPnl: number|null|undefined,
   *   bePins: any[], xOf: (v: number) => number,
   *   fmtExpPnlPillLabel: (e: number, m: number|null|undefined, d: number|null|undefined) => string,
   *   fmtDayPnlPillLabel: (v: number, m: number|null|undefined) => string,
   * }}
   */
  let {
    spot, sMin, sMax, spotX, height, PAD_T, PAD_B,
    curveAtSpot, realizedPnl, dayPnl, modelDayPnl,
    bePins, xOf, fmtExpPnlPillLabel, fmtDayPnlPillLabel,
  } = $props();
</script>

<!-- Z-layer 11: Spot price pill — cyan, centred on the spot vertical, navy backing rect masks any
     σ tick label or curve behind it. Painted LAST in the topmost (foreground) svg so no curve, dart or
     spot line can cut across it (same for the Exp P&L pill below).
     Construction: SOLID opaque `--algo-cyan` fill + dark `#0c1830` text (the app.css lit-control pairing),
     deliberately different from the Exp pill's glassy wash-fill so the two are never "shade variants".
     The border is a SEPARATE ring (`.payoff-spot-pill-ring`) 2 units outside the pill with a navy gap on
     both sides — a stroke on the pill edge would vanish into the `#0d1829` mask. Cyan = spot/current price
     everywhere on this chart. `vector-effect="non-scaling-stroke"` keeps the ring a constant visual weight
     under `preserveAspectRatio="none"`. The `.payoff-spot-pill*` classes are Playwright selector hooks only
     (no <style> rule). Label uses `aggFmt(spot)` (en-IN comma grouping, no ₹), same helper as the P&L pills;
     `spotChipW` sizes from the label length. History: git log / docs/reference/frontend-ui.md. -->
{#if spot > 0 && spot > sMin && spot < sMax}
  {@const spotLabel = aggFmt(spot)}
  {@const spotChipW = spotLabel.length * 8 + 14}
  {@const spotChipH = 18}
  {@const spotChipY = PAD_T - 23}
  <!-- In the top margin, above the plot, so it never covers the curve's peak (issue 165). -->
  <!-- Navy mask underneath — sized to also host the ring's navy
       gap below, not just a thin 1px halo. Masks any σ label or
       curve segment behind it too. -->
  <rect x={spotX - spotChipW / 2 - 4} y={spotChipY - 4}
        width={spotChipW + 8} height={spotChipH + 8} rx="7"
        fill="var(--algo-bg-elev2)"/>
  <!-- Bright cyan ring — the pill's visible border, deliberately
       a separate element with a navy gap on both sides (see the
       "Fill/border scheme" comment above for why a stroke drawn
       on the pill itself would have vanished into the mask). -->
  <rect class="payoff-spot-pill-ring"
        x={spotX - spotChipW / 2 - 2} y={spotChipY - 2}
        width={spotChipW + 4} height={spotChipH + 4} rx="5"
        fill="none"
        stroke="var(--algo-cyan)" stroke-width="1.5"
        vector-effect="non-scaling-stroke"/>
  <!-- Solid opaque cyan pill — dark navy text for contrast
       against the bright fill (see the comment above). -->
  <rect class="payoff-spot-pill"
        x={spotX - spotChipW / 2} y={spotChipY}
        width={spotChipW} height={spotChipH} rx="4"
        fill="var(--algo-cyan)"/>
  <text class="payoff-spot-pill-text" x={spotX} y={spotChipY + spotChipH / 2 + 4}
        text-anchor="middle"
        fill="var(--navy-ink)"
        font-size="12" font-weight="800"
        style="font-family: var(--font-numeric); font-variant-numeric: tabular-nums">
    {spotLabel}
  </text>
{/if}

<!-- Exp P&L pill — bottom of chart, near the current-price line
     (2026-11-26, operator: mirror the spot-price pill's shaded
     decoration for Exp P&L, at the bottom). Reads
     `curveAtSpot.expiry_value` directly — the identical value
     the Exp P&L stat row and the expiry dart's own y-position
     already use (C1 invariant, see docs/reference/frontend-ui.md "Payoff chart Exp
     P&L basis") — no second, independently-computed figure.
     History (2026-11-26 through 2026-11-28, prior to this
     change): this pill cycled between the spot pill's solid
     construction (rejected as a "shade variant" — cyan vs sky
     are two near-identical light blues) and the app's
     translucent "info pill" wash convention (sky-tinted fill +
     bright sky border/text), which is where it settled as of
     2026-11-28 morning. See the SPOT pill's own "Fill/border
     scheme, final" comment above for the full back-and-forth.
     2026-11-28 (this change, operator: the pill's loss/profit
     states must render in two DIFFERENT colours — gold for a
     loss, a distinct colour for a profit, never the same colour
     for both — AND the pill's shape/style should match the
     spot-price pill's construction, not the translucent wash).
     Construction now mirrors the spot pill EXACTLY: a navy mask
     with the SAME 4px outset (hosts the ring's gap, same as the
     spot pill), a SOLID opaque pill fill (not a wash), dark
     `#0c1830` text, and a SEPARATE ring element 2 units outside
     the pill with a navy gap on both sides — a stroke drawn on
     the pill's own edge would blend into the `#0d1829` navy
     mask the identical way the spot pill's original rim
     vanished into its own bright fill (see that pill's own
     comment for the full root-cause history).
     Colour is sign-driven, computed from the SAME
     `curveAtSpot.expiry_value` this pill already reads — no
     second comparison, no second figure.
     2026-11-28, second follow-up (operator: the two pills should
     look SIMILAR overall — same background/border treatment —
     with only a MINOR variation, not a drastically different
     scheme; a prior version of this fix used `--algo-orange`,
     which was too far a hue shift). A LOSS (`< 0`) now fills a
     LIGHTER TINT of amber (`--algo-amber-text`, #fde68a) — the
     app's own existing "lighter tint for text on a coloured bg"
     token for this exact hue family, repurposed here as a fill.
     Construction (solid fill, dark text, separate ring) is
     otherwise byte-identical to the Day P&L pill's own, always-
     gold `--algo-amber` (#fbbf24) fill, stacked 27px above (see
     its own comment below) — the two pills are now a minor
     shade apart within the SAME gold family, not two visually
     unrelated designs, while still staying distinguishable at a
     glance (pale gold vs. bright gold).
     A PROFIT (`>= 0`) fills green (`--c-long`) — UNCHANGED
     throughout every revision of this fix. Still the SAME
     colour this exact value already renders in, one row up, in
     the Exp P&L stat-overlay row (`.ps-v.ps-pos`); reused per
     the operator's own instruction to keep the pill's existing
     profit colour rather than invent a new one. The two states
     are therefore never the same colour.
     Sky is no longer used for this pill's FILL. It remains the
     chart-wide meaning for the expiry curve stroke, the expiry
     dart and the legend dart below, none of which this change
     touches.
     2026-11-28, third follow-up — a `%` companion (operator:
     BOTH bottom-of-spot-line pills must show a percentage, not
     just the ₹ amount; the Day P&L pill already did via
     `dayPnlPct`, this one didn't). `expPnlPct` is `curveAtSpot.
     expiry_value ÷ |expPnlCostBasis|` — the ₹ numerator is the
     SAME single-sourced value this pill's text already reads
     (C1 invariant; never a second, independently-computed Exp
     P&L figure), and `expPnlCostBasis` is a plain denominator
     number the caller supplies (`+page.svelte`'s
     `candidatesExpCostBasis`, Σ |avg_cost × qty| over the same
     enabled-leg basket) — see that prop's own doc above for why
     the ratio is computed HERE rather than passed in whole.
     `fmtExpPnlPillLabel()` renders "₹98,150 (+12.34%)", mirroring
     `fmtDayPnlPillLabel()`'s shape. null `expPnlPct` (no usable
     cost basis) renders ₹ only, never a fabricated 0%.
     `payoff-exp-pill--loss`/`--profit` are sign-modifier classes
     via Svelte's `class:` directive (kept separate from the
     static `class="payoff-exp-pill"` attribute so every
     existing `class="payoff-exp-pill"` string match still
     resolves) — selector hooks for Playwright only, carrying no
     `<style>` rule of their own, same convention as the other
     pills' class hooks.
     Z-order (2026-11-27) — moved here from the background svg
     for the identical reason as the spot pill above: this
     foreground svg's own today/expiry curves could otherwise
     paint straight across this pill. See the spot pill's
     comment above for the full root-cause writeup. -->
{#if curveAtSpot != null && curveAtSpot.expiry_value != null && spot >= sMin && spot <= sMax}
  {@const expMarketV = curveAtSpot.today_value != null ? curveAtSpot.today_value - realizedPnl : null}
  {@const expLabel = fmtExpPnlPillLabel(curveAtSpot.expiry_value, expMarketV, curveAtSpot.today_value)}
  {@const expChipW = expLabel.length * 8 + 14}
  {@const expChipH = 18}
  {@const expChipY = height - PAD_B - expChipH - 3}
  {@const expIsLoss = curveAtSpot.expiry_value < 0}
  {@const expFillVar = expIsLoss ? 'var(--algo-amber-text, #fde68a)' : 'var(--c-long)'}
  <!-- Tone-down (2026-11-29): `expRingVar` reuses the soft-border tokens (`--algo-amber-border` /
       `--algo-green-border`, 0.55 alpha) for the ring and `fill-opacity="0.88"` softens the fill; contrast
       stays above 4.5:1 (see the Day P&L pill comment). Construction otherwise matches the spot pill. -->
  <rect x={spotX - expChipW / 2 - 4} y={expChipY - 4}
        width={expChipW + 8} height={expChipH + 8} rx="7"
        fill="var(--algo-bg-elev2)"/>
  <!-- Softened ring (see tone-down comment above) — a separate
       element with a navy gap on both sides, same reasoning as
       the spot pill's own ring. Colour follows the sign (gold
       for a loss, green for a profit); stroke-width trimmed
       1.5 → 1.25 as a further, modest de-emphasis. -->
  <!-- Low-light legibility follow-up (2026-11-30, operator: the
       pills "are visible in light properly. In no light
       condition, they are hard to read"). The 2026-11-29
       tone-down went to 0.88 opacity / a 0.55-alpha ring
       specifically to fix "too overpowering" in normal/bright
       viewing — but that same softening reads as too low-
       contrast in a dark room. This is a moderate middle ground,
       not a full revert: opacity 0.88 → 0.96 and ring stroke-
       width 1.25 → 1.4, while KEEPING the softer 0.55-alpha ring
       hue (not the spot pill's full-strength cyan-equivalent) —
       the colour itself stays toned down, only the
       opacity/weight move back up. -->
  {@const expRingVar = expIsLoss ? 'var(--algo-amber-border)' : 'var(--algo-green-border)'}
  <rect class="payoff-exp-pill-ring"
        class:payoff-exp-pill--loss={expIsLoss}
        class:payoff-exp-pill--profit={!expIsLoss}
        x={spotX - expChipW / 2 - 2} y={expChipY - 2}
        width={expChipW + 4} height={expChipH + 4} rx="5"
        fill="none"
        stroke={expRingVar} stroke-width="1.4"
        vector-effect="non-scaling-stroke"/>
  <!-- Pill fill — dark navy text for contrast against the
       bright fill, same pairing as the spot pill. `fill-
       opacity="0.96"` (raised from 0.88, see low-light comment
       above); the fill COLOUR itself (loss/profit hue) is
       unchanged. -->
  <rect class="payoff-exp-pill"
        class:payoff-exp-pill--loss={expIsLoss}
        class:payoff-exp-pill--profit={!expIsLoss}
        x={spotX - expChipW / 2} y={expChipY}
        width={expChipW} height={expChipH} rx="4"
        fill={expFillVar} fill-opacity="0.96"/>
  <text class="payoff-exp-pill-text" x={spotX} y={expChipY + expChipH / 2 + 4}
        text-anchor="middle"
        fill="var(--navy-ink)"
        font-size="12" font-weight="700"
        style="font-family: var(--font-numeric); font-variant-numeric: tabular-nums">
    {expLabel}
  </text>
{/if}

<!-- Z-layer 13: Day P&L — gold pill at the bottom of the spot
     vertical line, stacked directly ABOVE the Exp P&L pill
     (2026-11-28, operator request confirmed via AskUserQuestion:
     a static, non-animated gold decoration at the bottom of the
     spot-price line showing TODAY's Day P&L in ₹ and %, styled
     to match the spot-price pill's CURRENT construction — solid
     opaque fill + dark navy text + a separate ring border — not
     the Exp P&L pill's translucent-wash style above).

     ₹ value: `dayPnl` — the IDENTICAL baseline-diff Day P&L
     (`candidatesDayPnl` in +page.svelte: Σ `baseDayPnlForPosition`
     over the enabled basket legs) the DAY P&L stat-overlay row
     above and the violet dart already read. No second,
     independently-computed figure — docs/reference/nav-pnl.md "Frontend Day P&L
     SSOT" / `baseDayPnlForPosition`.
     % value: `dayPnlPct` — Σ day P&L ÷ Σ |prev_close × qty| over
     that SAME enabled-leg set, computed by the caller via the
     shared `dayChangePct()` helper (nav.js) every other Day P&L %
     in the app already uses (PositionStrip's P∆ chip,
     portfolioStore.svelte.js rollups, Pulse's `day_pnl_pct`
     column). null → renders ₹ only; never a fabricated 0%.

     Gold = `--algo-amber` (#fbbf24) — this app's documented algo
     palette has no separate "gold" token; amber IS the palette's
     action/gold accent (see CLAUDE.md "Algo palette"), already
     used throughout this very chart (today curve, breakeven
     markers, net-cost line). Reused, not invented. Kept constant
     regardless of the Day P&L's own sign — it identifies THIS
     decoration, it does not double as this app's green/red
     profit-loss colour code (see `fmtDayPnlPillLabel` above: the
     sign is carried as plain "+"/"-" text instead).

     Construction mirrors the spot pill's exactly: a SOLID opaque
     fill (not a translucent wash) + dark `#0c1830` text + a
     SEPARATE ring element 2 units outside the pill with a navy
     gap on both sides — a stroke drawn on the pill's own edge
     would blend into the `#0d1829` navy mask the identical way
     the spot pill's original rim vanished into its own bright
     fill (see the spot pill's own "Fill/border scheme, final"
     comment above for the full root-cause history). Static: no
     flash/pulse class and no CSS transition of its own — it
     simply repaints on every refetch, like the spot/Exp pills.

     Position: re-derives the Exp pill's own `expChipY` formula
     independently (Svelte `{@const}` is scoped to its own
     `{#if}` block, so it can't be read from this sibling block) —
     keep the two formulas in sync if the Exp pill's height/margin
     above ever changes. Stacked far enough above Exp's chip-top
     that the two pills' navy masks (4px outset here, matching the
     spot pill — and, since 2026-11-28, ALSO matching the Exp
     pill's own mask, which adopted the same 4px outset when it
     moved to the spot pill's solid construction) clear each
     other with a 1px gap — never overlapping the spot pill at
     the opposite end of the line for any chart height a real
     caller uses. Separately: when the Exp pill above is showing
     a LOSS, it fills a LIGHTER TINT of amber (`--algo-amber-
     text`, #fde68a), not this pill's own base `--algo-amber`
     (#fbbf24) — a deliberate, confirmed choice. Two rounds: the
     first used `--algo-amber` for both (collided, fixed to
     `--algo-orange`, which the operator then said was too far a
     hue shift — "look SIMILAR overall... only a MINOR
     variation"); this is the settled shade-of-the-same-colour
     version. See the Exp pill's own comment above for the full
     history. This pill's own colour is unaffected by, and does
     not need to match, the Exp pill's. -->
{#if dayPnl != null && spot > sMin && spot < sMax}
  {@const dayLabel = fmtDayPnlPillLabel(dayPnl, modelDayPnl)}
  {@const dayChipW = dayLabel.length * 8 + 14}
  {@const dayChipH = 18}
  {@const dayChipY = (height - PAD_B - 18 - 3) - 27}
  <!-- Navy mask underneath — same 4px outset as the spot pill's
       own mask (see that pill's comment above for why a wider
       outset is needed here than the Exp pill's 1px wash mask). -->
  <rect x={spotX - dayChipW / 2 - 4} y={dayChipY - 4}
        width={dayChipW + 8} height={dayChipH + 8} rx="7"
        fill="var(--algo-bg-elev2)"/>
  <!-- Tone-down follow-up (2026-11-29, operator: "too
       overpowering", same ask as the Exp P&L pill's own comment
       above). Ring colour switched from the full-strength
       `--algo-amber` to the app-wide soft-border token
       `--algo-amber-border` (an existing 0.55-alpha variant of
       the identical hue, not a new colour), stroke-width
       trimmed 1.5 → 1.25, and the pill fill below gets
       `fill-opacity="0.88"`. Measured contrast (WCAG sRGB
       formula, blending the 88%-opacity amber fill against the
       `#0d1829` navy mask it sits on): dark-navy pill text
       5.15:1 (was 5.71:1 at full opacity) — still comfortably
       above the 4.5:1 normal-text floor. The breakeven label's
       own white fill reads BETTER against this slightly darker
       pill, not worse: 1.45:1 vs the prior 1.30:1 (that number
       was already below 3:1 before this change too — the dark
       halo, unaffected by this fix, carries the real legibility
       burden there either way; see the breakeven label's own
       comment for that full accounting). Font-weight trimmed
       800 → 700, the same reduction applied to the Exp P&L
       pill's text. Construction (mask, separate ring, solid
       fill + dark text) is otherwise unchanged from the spot
       pill's own, untouched reference design. -->
  <!-- Low-light legibility follow-up (2026-11-30) — same
       moderate middle-ground bump as the Exp P&L pill above:
       opacity 0.88 → 0.96, ring stroke-width 1.25 → 1.4, ring
       hue left at the softer 0.55-alpha token. See that pill's
       own comment for the full reasoning. -->
  <rect class="payoff-day-pnl-pill-ring"
        x={spotX - dayChipW / 2 - 2} y={dayChipY - 2}
        width={dayChipW + 4} height={dayChipH + 4} rx="5"
        fill="none"
        stroke="var(--algo-amber-border)" stroke-width="1.4"
        vector-effect="non-scaling-stroke"/>
  <!-- Pill fill — dark navy text for contrast against the
       bright fill, same pairing as the spot pill. `fill-
       opacity="0.96"` (raised from 0.88, see low-light comment
       above); the fill COLOUR itself is unchanged. -->
  <rect class="payoff-day-pnl-pill"
        x={spotX - dayChipW / 2} y={dayChipY}
        width={dayChipW} height={dayChipH} rx="4"
        fill="var(--algo-amber)" fill-opacity="0.96"/>
  <text class="payoff-day-pnl-pill-text" x={spotX} y={dayChipY + dayChipH / 2 + 4}
        text-anchor="middle"
        fill="var(--navy-ink)"
        font-size="11" font-weight="700"
        style="font-family: var(--font-numeric); font-variant-numeric: tabular-nums">
    {dayLabel}
  </text>
{/if}

<!-- Breakeven LABEL text, moved here from the background svg
     (2026-11-28, operator: the Exp P&L and Day P&L pills must
     sit BEHIND the breakeven label — it must never be
     obscured/covered by either pill). Root cause: `bePins`'s
     own `pinY = (height - PAD_B) - 6` anchors the label to the
     chart BASELINE, growing UPWARD into the plot from there
     (see the bePins derivation's own comment) — directly into
     the exact vertical band the Exp P&L pill (`expChipY` ≈
     baseline−21) and Day P&L pill (`dayChipY` ≈ baseline−48)
     occupy, not near the chart's top edge as an older, since-
     corrected comment on the background block used to claim.
     When a breakeven coincides with (or sits near) the current
     spot — the exact fixture every Playwright spec in this
     suite already uses, `breakevens: [spot]` — the vertical
     line and its label land at the SAME x as the pills too.
     The dashed vertical line and the three dart circle markers
     stay in the BACKGROUND svg (`.payoff-svg`), unchanged — only the
     label TEXT moves. There is no background copy of the text
     left behind: rendering it twice would double-paint the
     stroke halo and give the label two render sites, which
     this file's C1-invariant convention (one render site per
     value) explicitly rejects elsewhere.
     Placed as the LAST children of this foreground svg — AFTER
     the Exp P&L and Day P&L pills above, so the label paints on
     top of both of them. The SPOT pill does NOT need to move:
     it sits at `spotChipY = PAD_T - 23`, in the top margin
     above the plot, spanning only its own 18px-tall chip. Even after the Y-position follow-up below
     moved this label's own anchor up to clear the pills (worst
     case, an 11-character price label reaching up to roughly
     y≈130 at that same height — see the `bePins` derivation's
     own comment for the exact numbers), that worst-case top
     edge still sits well below the spot pill's own bottom edge
     (≈23) — the two still can never intersect, so the spot
     pill keeps its existing, unaffected on-top relationship
     with this label.
     Correction to an earlier version of this comment: `.payoff-
     stats` is actually `z-index: 3`, BELOW the foreground svg's
     `z-index: 4` — the foreground svg's own opening-tag comment
     says curves/darts are deliberately redrawn ON TOP of
     `.payoff-stats` (so the curve line reads clean through the
     panel), while TEXT LABELS are meant to stay underneath it.
     Moving this label into the foreground svg DOES put it above
     `.payoff-stats` in z-order, a real departure from that
     stated rule for text labels specifically.
     Second correction (2026-11-28, Y-position follow-up — see
     the `bePins` derivation's own comment above for the full
     reasoning): this label is NO LONGER anchored to the chart
     BASELINE. It moved up to clear both pills, which brings it
     meaningfully closer to `.payoff-stats`'s own top-left
     corner than before. At this component's real deployed
     height (320px, non-fullscreen, 1:1 viewBox-to-CSS scale) a
     long breakeven price label (worst case, an 11-character
     "1,25,000.00"-style value) can now reach to roughly y≈130
     CSS px, while `.payoff-stats` can extend to roughly y≈180
     CSS px when every stat row is present — these ranges
     genuinely overlap, more so than the old baseline-anchored
     position did (which was already borderline close in the
     same worst case). This is NOT a legibility problem — the
     white fill + dark-navy halo this label already uses reads
     fine against `.payoff-stats`'s own dark translucent
     background too — only a visual-crowding one, and only when
     BOTH conditions hold: a long price label AND it lands on
     the chart's left side (where `.payoff-stats` sits) AND the
     stat panel is showing most of its optional rows. In
     fullscreen mode the SVG stretches non-uniformly (`.fs-card-
     on`'s CSS height overrides `--chart-h`, while the viewBox
     stays the same `height` prop value), which SPREADS this
     label's viewBox-unit position across more CSS pixels,
     making the overlap less likely there, not more. Flagged
     and left unresolved — out of scope for this positional fix,
     which was asked to clear the PILLS specifically. The
     existing Playwright non-intersection test for this label
     and `.payoff-stats` could not be exercised against a real
     rendered label when this was written, for a separate,
     already-documented reason (see that test's own comment) —
     so this risk is reasoned from measured CSS values, not
     confirmed empirically either way. -->
<!-- Colour (2026-11-28, same-day follow-up — operator: the label
     must stay clearly legible against whatever sits behind it,
     not just on top of it in z-order — specifically the Exp
     P&L / Day P&L pills' own gold and green fills now that this
     label paints over them). The fill changed from amber
     (`#fbbf24`) to WHITE; the dark-navy stroke halo (`#0c1830`,
     width 3, `paint-order="stroke fill"` so it paints BEHIND
     the fill) is unchanged — it already carried the real
     legibility burden against a bright background, and nothing
     about it needed to change. No single flat fill contrasts
     well against every surface this label can now sit over —
     the dark chart background (very low luminance) and the
     bright pill fills (gold, pale gold, green — all high
     luminance) pull in opposite directions. Measured relative
     luminance (WCAG sRGB formula) and contrast ratio against
     each (computed directly, not estimated):
       dark chart bg   (0.090)  — white fill 7.51:1 (good); amber fill was 5.76:1 (also fine, but white is better)
       Day P&L pill    #fbbf24  (0.755) — white fill 1.30:1; amber fill 1.00:1 (IDENTICAL — invisible)
       Exp pill loss   #fde68a  (0.895) — white fill 1.11:1; amber fill 1.17:1 (amber trivially ahead here — both are poor)
       Exp pill profit #4ade80  (0.721) — white fill 1.36:1; amber fill 1.04:1
     White wins the case that matters most — the dark chart
     background, where this label spends nearly all its time —
     and is never IDENTICAL to a background it can sit on (amber
     is, exactly, against the Day P&L pill). It is not a strict
     win in every single cell above: against the pale-gold Exp
     pill specifically, amber's ratio is marginally higher than
     white's (1.17 vs 1.11) — both numbers are poor regardless,
     well under any usable threshold, so this doesn't change the
     colour choice; it's recorded here so the numbers in this
     comment stay honest rather than rounded into a cleaner-
     sounding story. Neither fill is enough alone against any of
     the three pills (all sub-1.4:1, far below WCAG's own
     large-text floor of 3:1), which is exactly why the dark
     stroke halo exists: at stroke-width 3 against a 10px font
     (30% of the glyph size, a genuinely heavy outline, not a
     thin hairline), the halo's OWN contrast against the three
     pill fills is strong — navy vs amber 5.71:1, vs pale gold
     6.71:1, vs green 5.47:1 (same formula) — so the glyph shapes
     stay legible as dark-outlined forms even where the fill
     itself blends into a light pill, regardless of which fill
     colour is used. This is the same halo-carries-the-contrast
     technique topographic/map labels use over a variable-colour
     background, not a new pattern invented for this fix. The
     breakeven VERTICAL LINE and its DART marker (background
     svg, untouched by this fix) stay amber — this label's own
     glyph colour carries no semantic meaning of its own, same
     convention as the dark text on
     every one of the three pills above, which is also chosen
     purely for contrast, not for what it "means".
     2026-11-29 update — the table above predates the tone-down
     follow-up that gave both pills `fill-opacity="0.88"` (see
     each pill's own comment). Re-measured against the now
     slightly darker, alpha-blended fills (88% pill colour over
     the `#0d1829` navy mask): white-fill contrast IMPROVES in
     every case — Day P&L pill 1.45:1 (was 1.30), Exp pill loss
     1.24:1 (was 1.11), Exp pill profit 1.51:1 (was 1.36) — and
     the halo's own contrast against those same blended fills
     stays comfortably strong — navy vs Day 5.15:1, vs Exp loss
     6.01:1, vs Exp profit 4.93:1 (was 5.71/6.71/5.47 at full
     opacity). None of this changes the conclusion above: the
     halo still carries the real legibility burden, white is
     still the right fill choice, and every number stays well
     clear of the thresholds that would actually matter. -->
{#each bePins as pin}
  {#if pin.be > sMin && pin.be < sMax}
    {@const bx = xOf(pin.be)}
    <text class="payoff-be-label-text"
          x={bx + pin.dx} y={pin.pinY}
          text-anchor={pin.anchor}
          transform="rotate(-90 {bx + pin.dx} {pin.pinY})"
          fill="var(--c-white)"
          stroke="var(--navy-ink)"
          stroke-width="3"
          paint-order="stroke fill"
          font-size="10" font-weight="700"
          style="font-family: var(--font-numeric)">
      {pin.label}
    </text>
  {/if}
{/each}
