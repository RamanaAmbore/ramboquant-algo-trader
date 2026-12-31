<script>
  // EquityCurve — cumulative P&L over time as one SVG line. Built
  // for the Sandbox simulator (/admin/execution, formerly "Lab"): an
  // "equity curve" view that answers
  // "did this strategy make money over the run?" without needing
  // a separate analytics page. Industry-standard chart on any
  // backtest / forward-test tool (AlgoTest, QuantConnect, NinjaTrader,
  // TradingView Strategy Tester).
  //
  // Y-axis: raw ₹ P&L, with a horizontal reference line at 0 so the
  // operator can see "above zero = winning, below = losing" at a
  // glance. X-axis: timestamps from each captured tick.

  import { untrack } from 'svelte';
  import CardHeader from '$lib/CardHeader.svelte';
  import { priceFmt } from '$lib/format';
  import { createChartRefreshPulse } from '$lib/data/chartRefreshPulse.svelte.js';
  import ChartCrosshair from '$lib/ChartCrosshair.svelte';
  import { chartSize } from '$lib/actions/chartSize.js';
  import ChartPopup from '$lib/ChartPopup.svelte';
  import {
    buildIndexSamples, indexXDomain, valueYDomain, buildLinePath,
    buildFilledAreaPath, buildYTicksFromDomain, buildIndexXLabels,
    nearestIndexSample,
  } from '$lib/data/equityCurveGeom.js';

  /** @type {{
   *   ticks?:          Array<{ts: string, pnl: number}>,
   *   height?:         number,
   *   title?:          string,
   *   scrubbedTs?:     string | null,
   *   points?:         Array<[number, number]> | null,
   *   benchmarkPoints?: Array<[number, number]> | null,
   * }} */
  const { ticks = [], height = 180, title = 'Equity curve',
          scrubbedTs = null, points = null, benchmarkPoints = null } = $props();

  // Sprint 29 — SessionsList.svelte's completed-session equity curve
  // comes as [tick_index, value] pairs (no real timestamp — the
  // backend's `compute_session_summary()` downsamples a tick-INDEXED
  // series, not a wall-clock one; see mode_session_summary.py). `points`
  // is the alternate data source for that shape: when non-null
  // (including `[]` — a session with zero recorded ticks, a real,
  // confirmed answer, not "no data yet"), every derived value below
  // branches to read from it instead of `ticks`. When `points` stays
  // null (every existing caller — SimulatorPanel's live, in-progress
  // run), each derived below falls through to its ORIGINAL, untouched
  // `ticks`-based code — see equityCurvePointsMode.test.js for the
  // byte-for-byte regression pin on that fallback.
  const _ptSamples = $derived.by(() => buildIndexSamples(points));
  const _hasData = $derived(points != null ? _ptSamples.length > 0 : ticks.length > 0);

  // Sprint 30 — optional buy-and-hold benchmark overlay, SAME [tick_index,
  // value] shape as `points`, reusing the identical `buildIndexSamples()`/
  // `buildLinePath()` geometry helpers (no new pure-function math needed —
  // only the domain union below is new). `null`/`[]` (the default, and
  // every pre-Sprint-30 caller) means "no benchmark" — `_hasBenchmark` is
  // false, the domain/line-building below is a complete no-op for this
  // prop, and every existing `points`-only caller renders byte-identically
  // to before this sprint (see equityCurveBenchmarkOverlay.test.js).
  // Strategy-only elements (the fill area, `finalPnl` chip, `_hasData`,
  // and the hover/crosshair/tooltip) deliberately stay keyed to `points`/
  // `ticks` ALONE — the benchmark is a second line only, never a second
  // "did this run make money" headline figure.
  const _benchSamples = $derived.by(() => buildIndexSamples(benchmarkPoints));
  const _hasBenchmark = $derived(points != null && _benchSamples.length > 0);

  const _pulse = createChartRefreshPulse();
  $effect(() => {
    if (ticks.length) untrack(() => _pulse.notify('equity'));
  });

  // viewBox = the measured svg box (use:chartSize): 1 unit = 1 CSS px. The CSS
  // box keeps the 720:height shape (never below 3/4 of height on a phone).
  let W = $state(720);
  let _measuredH = $state(0);
  const H = $derived(_measuredH || height);
  function _setSize(/** @type {number} */ w, /** @type {number} */ h) {
    W = w; _measuredH = h;
    hover = null;   // its pixel position is stale
  }
  const PAD_L   = 60;
  const PAD_R   = 16;
  const PAD_T   = 12;
  const PAD_B   = 28;
  const innerW  = $derived(W - PAD_L - PAD_R);
  const innerH  = $derived(H - PAD_T - PAD_B);

  // ── Domains ──────────────────────────────────────────────────────
  // Sprint 30 — the domain union below only ever fires when a benchmark
  // is actually present (`_hasBenchmark`); the `points`-only branch is
  // the exact pre-Sprint-30 call (`indexXDomain(_ptSamples)` /
  // `valueYDomain(_ptSamples)`), so a `points`-only caller's chart frame
  // is byte-identical to before this sprint.
  const xDomain = $derived.by(() => {
    if (points != null) {
      return _hasBenchmark
        ? indexXDomain([..._ptSamples, ..._benchSamples])
        : indexXDomain(_ptSamples);
    }
    if (!ticks.length) return null;
    const ts = ticks.map((t) => Date.parse(t.ts)).filter(Number.isFinite);
    if (!ts.length) return null;
    const lo = Math.min(...ts), hi = Math.max(...ts);
    if (hi === lo) return { lo: lo - 500, hi: hi + 500 };
    return { lo, hi };
  });

  // Always include 0 in the y-domain so the reference line is visible.
  // Pad by 10 % of the range so the top/bottom values don't sit flush
  // against the axis frame.
  const yDomain = $derived.by(() => {
    if (points != null) {
      return _hasBenchmark
        ? valueYDomain([..._ptSamples, ..._benchSamples])
        : valueYDomain(_ptSamples);
    }
    if (!ticks.length) return { lo: -1, hi: 1 };
    const pnls = ticks.map((t) => Number(t.pnl) || 0);
    let lo = Math.min(0, ...pnls);
    let hi = Math.max(0, ...pnls);
    const pad = Math.max((hi - lo) * 0.1, 1);
    return { lo: lo - pad, hi: hi + pad };
  });

  const xOf = (/** @type {number} */ tMs) => {
    if (!xDomain) return PAD_L;
    return PAD_L + ((tMs - xDomain.lo) / (xDomain.hi - xDomain.lo)) * innerW;
  };
  const yOf = (/** @type {number} */ v) => {
    return PAD_T + ((yDomain.hi - v) / (yDomain.hi - yDomain.lo)) * innerH;
  };

  // ── Line + zero ref ──────────────────────────────────────────────
  const linePath = $derived.by(() => {
    if (points != null) return buildLinePath(_ptSamples, xOf, yOf);
    if (!ticks.length || !xDomain) return '';
    let d = '';
    for (let i = 0; i < ticks.length; i++) {
      const t = Date.parse(ticks[i].ts);
      if (!Number.isFinite(t)) continue;
      const x = xOf(t);
      const y = yOf(Number(ticks[i].pnl) || 0);
      d += (i === 0 ? `M${x.toFixed(2)},${y.toFixed(2)}`
                    : ` L${x.toFixed(2)},${y.toFixed(2)}`);
    }
    return d;
  });

  // Sprint 30 — buy-and-hold benchmark line, built with the SAME
  // `buildLinePath()` helper the strategy's own `points` branch already
  // uses (no new geometry function needed). Empty string (no path drawn)
  // whenever there's no benchmark to show.
  const benchLinePath = $derived.by(() => {
    if (!_hasBenchmark) return '';
    return buildLinePath(_benchSamples, xOf, yOf);
  });

  // Fill polygon — area between the line and zero (green above,
  // red below). Two paths so each side gets its own fill colour.
  // Both polygons are clipped at y=yOf(0) so the operator sees a
  // sharp transition where P&L crosses zero.
  const filledArea = $derived.by(() => {
    if (points != null) return buildFilledAreaPath(_ptSamples, xOf, yOf);
    if (!ticks.length || !xDomain) return '';
    let d = '';
    for (let i = 0; i < ticks.length; i++) {
      const t = Date.parse(ticks[i].ts);
      if (!Number.isFinite(t)) continue;
      const x = xOf(t);
      const y = yOf(Number(ticks[i].pnl) || 0);
      d += (i === 0 ? `M${x.toFixed(2)},${yOf(0).toFixed(2)} L${x.toFixed(2)},${y.toFixed(2)}`
                    : ` L${x.toFixed(2)},${y.toFixed(2)}`);
    }
    // Close back to zero.
    const lastT = Date.parse(ticks[ticks.length - 1].ts);
    if (Number.isFinite(lastT)) d += ` L${xOf(lastT).toFixed(2)},${yOf(0).toFixed(2)} Z`;
    return d;
  });

  // ── Y-axis ticks (5 evenly spaced) + 0 always included ───────────
  const yTicks = $derived.by(() => {
    if (points != null) return buildYTicksFromDomain(yDomain, _ptSamples.length > 0);
    if (!ticks.length) return [];
    const out = [];
    const step = (yDomain.hi - yDomain.lo) / 4;
    for (let i = 0; i <= 4; i++) out.push(yDomain.lo + i * step);
    // Force a tick at 0 (rounding error tolerance).
    if (!out.some((v) => Math.abs(v) < step * 0.05)) out.push(0);
    return out.sort((a, b) => a - b);
  });

  // ── X-axis labels (4 evenly spaced HH:MM:SS) ─────────────────────
  const xLabels = $derived.by(() => {
    if (!xDomain) return [];
    if (points != null) return buildIndexXLabels(xDomain, xOf);
    const out = [];
    for (let i = 0; i < 4; i++) {
      const t = xDomain.lo + ((xDomain.hi - xDomain.lo) * i) / 3;
      const d = new Date(t);
      const hh = String(d.getHours()).padStart(2, '0');
      const mm = String(d.getMinutes()).padStart(2, '0');
      const ss = String(d.getSeconds()).padStart(2, '0');
      out.push({ x: xOf(t), label: `${hh}:${mm}:${ss}` });
    }
    return out;
  });

  // ── Hover crosshair — find nearest tick to pointer x ─────────────
  /** @type {{x:number,y:number,ts?:string,idx?:number,pnl:number}|null} */
  let hover = $state(null);
  function onPointerMove(/** @type {PointerEvent} */ ev) {
    if (points != null) {
      if (!_ptSamples.length || !xDomain) { hover = null; return; }
      const svg = /** @type {SVGSVGElement} */ (ev.currentTarget);
      const rect = svg.getBoundingClientRect();
      const xRel = ((ev.clientX - rect.left) / rect.width) * W;
      const idxVal = xDomain.lo + ((xRel - PAD_L) / innerW) * (xDomain.hi - xDomain.lo);
      const best = nearestIndexSample(_ptSamples, idxVal);
      hover = best ? { x: xOf(best.idx), y: yOf(best.pnl), idx: best.idx, pnl: best.pnl } : null;
      return;
    }
    if (!ticks.length || !xDomain) { hover = null; return; }
    const svg = /** @type {SVGSVGElement} */ (ev.currentTarget);
    const rect = svg.getBoundingClientRect();
    const xRel = ((ev.clientX - rect.left) / rect.width) * W;
    const tMs = xDomain.lo + ((xRel - PAD_L) / innerW) * (xDomain.hi - xDomain.lo);
    let best = ticks[0], bestD = Infinity;
    for (const t of ticks) {
      const d = Math.abs(Date.parse(t.ts) - tMs);
      if (d < bestD) { bestD = d; best = t; }
    }
    const tx = Date.parse(best.ts);
    hover = { x: xOf(tx), y: yOf(Number(best.pnl) || 0),
              ts: best.ts, pnl: Number(best.pnl) || 0 };
  }
  function onPointerLeave() { hover = null; }

  // Sprint 29 — hover label text; branches once here instead of inline
  // in the template, since the two modes have no shared timestamp to
  // format ("Tick N" vs. an HH:MM:SS slice of a real ISO string).
  const _hoverLabel = $derived.by(() => {
    if (!hover) return '';
    if (points != null) return `Tick ${hover.idx}`;
    return (hover.ts || '').slice(11, 19);
  });

  // ── Final P&L value for the header chip ──────────────────────────
  const finalPnl = $derived(points != null
    ? (_ptSamples.length ? Number(_ptSamples[_ptSamples.length - 1].pnl) || 0 : 0)
    : (ticks.length ? Number(ticks[ticks.length - 1].pnl) || 0 : 0));
  const pnlClass = $derived(
    finalPnl > 0 ? 'eq-final-up'
    : finalPnl < 0 ? 'eq-final-down' : 'eq-final-flat'
  );
</script>

<div class="eq-shell {_pulse.classOf('equity')}">
  <CardHeader {title} showControls={false} detectOverflow={false}>
    {#snippet right()}
      {#if _hasData}
        <span class="eq-final {pnlClass}">
          {finalPnl >= 0 ? '+' : ''}₹{priceFmt(finalPnl)}
        </span>
      {/if}
    {/snippet}
  </CardHeader>

  {#if !_hasData}
    <!-- Sprint 29 — the `points` path needs its own empty-state copy: a
         completed session with a genuinely empty equity_curve ([]) is a
         real, confirmed answer ("no ticks were recorded"), distinct
         from the live-sim "hasn't started yet" case below. -->
    <div class="eq-empty">
      {points != null
        ? 'No tick data recorded for this session.'
        : 'No P&L history yet. Start the sim to populate.'}
    </div>
  {:else}
    <div class="cp-frame">
    <svg viewBox="0 0 {W} {H}" use:chartSize={_setSize}
         style="aspect-ratio: 720 / {height}; min-height: {height * 0.75}px" preserveAspectRatio="none"
         class="eq-svg" role="img" aria-label="Equity P&L curve"
         onpointermove={onPointerMove} onpointerleave={onPointerLeave}>
      <!-- Plot-area background tint — first child so it sits behind
           all grid lines, paths, and labels. --chart-bg-tint in app.css. -->
      <rect class="chart-bg" x={PAD_L} y={PAD_T} width={innerW} height={innerH}
            fill="var(--chart-bg-tint)" rx="0"/>
      <!-- Filled area (green above zero, red below) -->
      <path d={filledArea}
            fill="url(#eq-grad-up)"
            opacity="0.18" class="data-path"/>
      <defs>
        <linearGradient id="eq-grad-up" x1="0" y1="0" x2="0" y2={H}
                        gradientUnits="userSpaceOnUse">
          <stop offset="0%" stop-color="var(--algo-green)" />
          <stop offset={`${(yOf(0) / H) * 100}%`} stop-color="var(--algo-green)" />
          <stop offset={`${(yOf(0) / H) * 100}%`} stop-color="var(--algo-red)" />
          <stop offset="100%" stop-color="var(--algo-red)" />
        </linearGradient>
      </defs>

      <!-- y-axis grid + labels -->
      {#each yTicks as v}
        <line x1={PAD_L} x2={W - PAD_R} y1={yOf(v)} y2={yOf(v)}
              class={Math.abs(v) < 0.001 ? 'chart-grid-zero' : 'chart-grid-line'} />
        <text x={PAD_L - 6} y={yOf(v) + 3} text-anchor="end"
              transform="rotate(-45 {PAD_L - 6} {yOf(v) + 3})"
              fill="var(--c-white)"
              font-size="11"
              font-weight={Math.abs(v) < 0.001 ? 700 : 600}>
          {v >= 0 ? '+' : '−'}{priceFmt(Math.abs(v))}
        </text>
      {/each}

      <!-- x-axis labels -->
      {#each xLabels as l}
        <line class="chart-grid-line-minor" x1={l.x} x2={l.x} y1={PAD_T} y2={H - PAD_B} />
        <text x={l.x} y={H - PAD_B + 14} text-anchor="middle"
              fill="var(--c-white)" font-size="11" font-weight="600">{l.label}</text>
      {/each}

      <!-- Line -->
      <path d={linePath} fill="none"
            stroke="var(--algo-amber)" stroke-width="1.8"
            stroke-linejoin="round" stroke-linecap="round"
            class="data-path"/>

      <!-- Sprint 30 — buy-and-hold benchmark overlay. Deliberately NOT
           amber/dashed (the scrubber anchor just below already uses
           amber dashed, and the strategy line above is solid amber) —
           a distinct hue (cyan, `--algo-cyan`) keeps the two lines
           unambiguous at a glance. Own `eq-benchmark-path` class so a
           Playwright spec can assert the distinct stroke/dash. -->
      {#if _hasBenchmark}
        <path d={benchLinePath} fill="none"
              stroke="var(--algo-cyan)" stroke-width="1.6"
              stroke-dasharray="6 3"
              stroke-linejoin="round" stroke-linecap="round"
              class="eq-benchmark-path"/>
      {/if}

      <!-- Replay-scrubber anchor (shared across all Lab charts via
           the scrubbedTs prop). When set and not over-ridden by a
           live hover, draws a vertical amber dashed line at the
           scrubbed timestamp so the operator can read the equity
           value at that historical moment. -->
      {#if scrubbedTs && !hover}
        {@const _stMs = Date.parse(scrubbedTs)}
        {#if Number.isFinite(_stMs) && xDomain}
          <line x1={xOf(_stMs)} x2={xOf(_stMs)} y1={PAD_T} y2={H - PAD_B}
                stroke="var(--algo-amber-70)" stroke-width="1.25"
                stroke-dasharray="4 3" />
        {/if}
      {/if}

      <!-- Hover crosshair + dot + value label -->
      {#if hover}
        <!-- showDot stays on (default): the dot is the P&L-signed marker, so
             its fill is green/red by sign via dotColor, outline white as before. -->
        <ChartCrosshair
          x={hover?.x} y={hover?.y}
          bounds={{ top: PAD_T, bottom: H - PAD_B, left: PAD_L, right: W - PAD_R }}
          mode="vertical"
          dotColor={(hover?.pnl ?? 0) >= 0 ? 'var(--c-long)' : 'var(--c-short)'}
          dotStroke="#fff"
        />
      {/if}
    </svg>
    {#if hover}
      <ChartPopup x={hover?.x} y={hover?.y} viewW={W} viewH={H}>
        <div class="chart-tooltip-ts">{_hoverLabel}</div>
        <div class="chart-tooltip-row">
          <span class="chart-tooltip-value" class:up={(hover?.pnl ?? 0) >= 0} class:down={(hover?.pnl ?? 0) < 0}>
            {(hover?.pnl ?? 0) >= 0 ? '+' : ''}₹{priceFmt(hover?.pnl)}
          </span>
        </div>
      </ChartPopup>
    {/if}
    </div>
    {#if _hasBenchmark}
      <!-- Sprint 30 — legend, same swatch+label convention
           MultiPriceChart.svelte's `.mpc-legend` already uses (Svelte
           scopes styles per component, so these are this component's
           own `eq-legend*` classes, not a shared import). -->
      <div class="eq-legend">
        <span class="eq-legend-row">
          <span class="eq-swatch eq-swatch-strategy"></span>
          Strategy
        </span>
        <span class="eq-legend-row">
          <span class="eq-swatch eq-swatch-benchmark"></span>
          Buy &amp; Hold
        </span>
      </div>
    {/if}
  {/if}
</div>

<style>
  .eq-shell {
    background: var(--card-bg-gradient);
    border: 1px solid var(--algo-amber-border-soft);
    border-left: 3px solid var(--c-action);
    border-radius: 4px;
    padding: 8px 12px;
    width: 100%;
    max-width: 960px;
    box-sizing: border-box;
  }
  .eq-shell :global(.card-header) { --ch-margin-bottom: var(--ch-stack-gap); }
  .eq-final {
    font-family: var(--font-numeric);
    font-size: var(--fs-lg);
    font-weight: 800;
    font-variant-numeric: tabular-nums;
  }
  .eq-final-up   { color: var(--c-long); }
  .eq-final-down { color: var(--c-short); }
  .eq-final-flat { color: var(--algo-slate); }
  .eq-svg {
    width: 100%;
    display: block;
    cursor: crosshair;
  }
  .eq-empty {
    color: var(--algo-muted);
    font-family: var(--font-numeric);
    font-size: var(--fs-sm);
    text-align: center;
    padding: 1.2rem 0;
  }

  /* Sprint 30 — benchmark legend. Same swatch+label shape as
     MultiPriceChart.svelte's `.mpc-legend`/`.mpc-legend-row`/
     `.mpc-swatch`, scoped locally since Svelte styles don't cross
     component boundaries. */
  .eq-legend {
    display: flex;
    flex-wrap: wrap;
    gap: 0.6rem 1rem;
    margin-top: 0.4rem;
    padding-top: 0.35rem;
    border-top: 1px solid var(--algo-amber-border-soft);
  }
  .eq-legend-row {
    display: inline-flex;
    align-items: center;
    gap: 0.35rem;
    font-family: var(--font-numeric);
    font-size: var(--fs-xs);
    color: var(--algo-muted);
  }
  .eq-swatch {
    display: inline-block;
    width: 14px;
    height: 0;
    border-top: 2px solid;
  }
  .eq-swatch-strategy {
    border-top-color: var(--c-action);
    border-top-style: solid;
  }
  .eq-swatch-benchmark {
    border-top-color: var(--algo-cyan);
    border-top-style: dashed;
  }
</style>
