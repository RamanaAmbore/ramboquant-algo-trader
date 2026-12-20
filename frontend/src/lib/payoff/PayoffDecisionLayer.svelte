<script>
  // SVG layer drawn behind the payoff curves: the 1σ/2σ expected-move band and
  // the 50% / 90% profit-capture hairlines. Renders nothing for an off chip.
  import { decisionPrefs } from '$lib/payoff/payoffDecisionPrefs.svelte.js';
  import { sigmaBand, captureLevels } from '$lib/payoff/payoffDecisionStats.js';
  import { moneyCompact } from '$lib/data/moneyFmt';

  let {
    decision = null, spot = null, iv = null, dte = null, sMin = 0, sMax = 0,
    xOf, yOf, left = 0, right = 0, top = 0, bottom = 0, avoidYs = [], clipId = '',
  } = $props();

  const band = $derived(decisionPrefs.sigma && decision
    ? sigmaBand({ spot, iv, dte, sMin, sMax }) : null);
  // Labels skip the top-right toggle/zoom stack (~84px tall), the bottom pill
  // band, and any y within 12px of another right-edge label (net-cost line).
  const levels = $derived(decisionPrefs.capture && decision
    ? captureLevels({ maxProfit: decision.maxProfit, ev: decision.ev })
        .map((l) => ({ ...l, y: yOf(l.value) }))
        .filter((l) => l.y > top && l.y < bottom)
    : []);
  const labelOk = (/** @type {number} */ y) =>
    y > top + 84 && y < bottom - 56 && avoidYs.every((/** @type {number} */ a) => Math.abs(a - y) > 12);
</script>

{#if band}
  <g class="pd-band" data-testid="pd-band" clip-path={clipId ? `url(#${clipId})` : undefined} pointer-events="none">
    <rect x={xOf(band.two[0])} y={top} width={Math.max(0, xOf(band.two[1]) - xOf(band.two[0]))} height={bottom - top}
          fill="var(--algo-sky-bg-soft)" data-testid="pd-band-2s"/>
    <rect x={xOf(band.one[0])} y={top} width={Math.max(0, xOf(band.one[1]) - xOf(band.one[0]))} height={bottom - top}
          fill="var(--algo-sky-bg)" data-testid="pd-band-1s"/>
  </g>
{/if}
{#if levels.length}
  <g class="pd-capture" data-testid="pd-capture" pointer-events="none">
    {#each levels as l (l.frac)}
      <line x1={left} x2={right} y1={l.y} y2={l.y} stroke="var(--c-long)" stroke-width="0.75"
            stroke-opacity="0.5" stroke-dasharray="2 3" data-testid={'pd-cap-line-' + Math.round(l.frac * 100)}/>
      {#if labelOk(l.y)}
        <text x={right - 2} y={l.y - 3} text-anchor="end" fill="var(--c-long)" fill-opacity="0.75"
              font-size="9" font-weight="600" data-testid={'pd-cap-label-' + Math.round(l.frac * 100)}
              style="font-family: var(--font-numeric); font-variant-numeric: tabular-nums">
          {Math.round(l.frac * 100)}% {moneyCompact(l.value)}
        </text>
      {/if}
    {/each}
  </g>
{/if}
