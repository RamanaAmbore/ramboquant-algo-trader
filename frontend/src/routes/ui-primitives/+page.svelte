<!--
  /ui-primitives — dev showcase for the shared UI primitives (Pill, Switch,
  Notice, ModalShell sizes, icons, .algo-btn, tokens). NOT linked from any
  nav; exists so each primitive has one browser-testable mount point
  (frontend/e2e/ui_primitives.spec.js) on both the dark and cream themes.
  Sits outside the (algo) and (public) groups on purpose: no auth, no API.
-->
<script>
  import CardHeader from '$lib/CardHeader.svelte';
  import EquityCurve from '$lib/EquityCurve.svelte';
  import MultiPriceChart from '$lib/MultiPriceChart.svelte';
  import PriceChart from '$lib/PriceChart.svelte';
  const _pcDemo = { ticks: [{ ts: '2026-12-24T03:45:00Z', ltp: 100 }, { ts: '2026-12-24T03:46:00Z', ltp: 101 }], events: [], kind: 'underlying' }; // stable ref: an inline literal re-fires PriceChart's data effect
  const _demoAt = (/** @type {number} */ i) => `2026-12-24T03:${String(i).padStart(2, '0')}:00Z`; // 08:30 IST onwards
  const _eqTicksDemo = Array.from({ length: 60 }, (_, i) => ({ ts: _demoAt(i), pnl: 40 * Math.sin(i / 6) }));
  const _legsDemo = ['CE', 'PE'].map((symbol, n) => ({
    symbol, color: n ? 'var(--c-short)' : 'var(--c-long)',
    ticks: Array.from({ length: 60 }, (_, i) => ({ ts: _demoAt(i), ltp: 100 + (n ? -1 : 1) * i / 4 })),
  }));
  import Pill from '$lib/Pill.svelte';
  import Switch from '$lib/Switch.svelte';
  import Notice from '$lib/Notice.svelte';
  import ModalShell from '$lib/ModalShell.svelte';
  import AgentFireModal from '$lib/AgentFireModal.svelte';
  import TrendIcon from '$lib/icons/TrendIcon.svelte';
  import CloseIcon from '$lib/icons/CloseIcon.svelte';
  import ExpandIcon from '$lib/icons/ExpandIcon.svelte';
  import { PILL_TONES, NOTICE_TONES, MODAL_SIZES } from '$lib/utils/uiPrimitives.js';

  let on = $state(false);
  let off = $state(true);
  /** @type {string} */
  let modalSize = $state('');
  let chMiddleOn = $state(false);
  let fireOpen = $state(false);
  const _fireDemo = { slug: 'demo-agent', name: 'Demo agent fired', tier: 'high', topic: 'risk', when: 'LTP above 100', condition: 'ltp > 100', sim_mode: true, branch: 'dev' };
</script>

{#snippet demo()}
  <div class="up-row" data-testid="pills">
    {#each PILL_TONES as t (t)}
      <Pill tone={t}>{t}</Pill>
    {/each}
    <Pill tone="info" size="md" title="Pill with hint">md + hint</Pill>
  </div>
  <div class="up-row" data-testid="switches">
    <Switch bind:checked={on} label="Alpha" />
    <Switch bind:checked={off} label="Beta" />
    <Switch checked={true} disabled ariaLabel="Disabled switch" />
  </div>
  <div class="up-col" data-testid="notices">
    {#each NOTICE_TONES as t (t)}
      <Notice tone={t}>{t} notice</Notice>
    {/each}
  </div>
  <div class="up-row" data-testid="icons">
    <TrendIcon /> <CloseIcon /> <CloseIcon size="sm" /> <ExpandIcon />
  </div>
  <div class="up-row" data-testid="buttons">
    {#each ['', 'primary', 'action', 'amber', 'danger', 'ghost', 'sky'] as tone (tone)}
      <button type="button" class="algo-btn {tone ? `algo-btn-${tone}` : ''}">{tone || 'default'}</button>
    {/each}
  </div>
  <div class="up-col" data-testid="card-headers">
    <div data-testid="ch-title-only"><CardHeader title="Title only" showControls={false} detectOverflow={false} /></div>
    <div data-testid="ch-empty-middle">
      <CardHeader title="Empty middle" showControls={false} detectOverflow={false}>
        {#snippet middle()}{/snippet}
      </CardHeader>
    </div>
    <div data-testid="ch-cond-middle">
      <CardHeader title="Conditional middle" showControls={false} detectOverflow={false}>
        {#snippet middle()}{#if chMiddleOn}<span class="up-mid">tabs</span>{/if}{/snippet}
      </CardHeader>
      <button type="button" class="algo-btn" data-testid="ch-toggle" onclick={() => (chMiddleOn = !chMiddleOn)}>toggle</button>
    </div>
    <div data-testid="ch-controls">
      <CardHeader title="Controls" detectOverflow={false} refreshAlwaysVisible onRefresh={() => {}} onDownload={() => {}} />
    </div>
    <div data-testid="ch-real-middle">
      <CardHeader title="Real middle" showControls={false} detectOverflow={false}>
        {#snippet middle()}<span class="up-mid">tabs</span>{/snippet}
      </CardHeader>
    </div>
  </div>
  <div class="up-row">
    <span class="tabular" data-testid="tabular">1,234.50</span>
    <span class="pos" data-testid="pos">+12.5</span>
    <span class="neg" data-testid="neg">-7.0</span>
  </div>
{/snippet}

<main class="up-page">
  <h1 class="up-h">UI primitives</h1>

  <section class="up-dark card-theme-dark" data-testid="dark">
    <h2 class="up-h2">Dark</h2>
    {@render demo()}
    <div class="up-col" data-testid="chart-headers">
      <EquityCurve title="Equity demo" points={[[0, 0], [1, 120], [2, 80]]} height={90} />
      <MultiPriceChart title="Legs demo" height={90} series={[]} />
      <div data-testid="price-chart-demo">
        <PriceChart mode="sim" symbol="NIFTY 50" height={90} data={_pcDemo} />
      </div>
    </div>
    <div class="up-col" data-testid="chart-series-demo">
      <EquityCurve title="Equity ticks demo" ticks={_eqTicksDemo} height={150} />
      <MultiPriceChart title="Legs series demo" height={220} series={_legsDemo} />
    </div>
    <div class="up-row" data-testid="fire-trigger">
      <button type="button" class="algo-btn" data-testid="open-agentfire" onclick={() => (fireOpen = true)}>agent fire</button>
    </div>
    <div class="up-row" data-testid="modal-triggers">
      {#each MODAL_SIZES as s (s)}
        <button type="button" class="algo-btn" data-testid={`open-${s}`} onclick={() => (modalSize = s)}>{s}</button>
      {/each}
    </div>
  </section>

  <section class="up-cream card-theme-cream" data-testid="cream">
    <h2 class="up-h2">Cream</h2>
    {@render demo()}
  </section>
</main>

{#if fireOpen}<AgentFireModal fire={_fireDemo} onClose={() => (fireOpen = false)} />{/if}

<ModalShell open={!!modalSize} size={modalSize} onClose={() => (modalSize = '')} ariaLabel="Size demo">
  <div class="up-panel algo-modal" data-testid="modal-panel">
    <p>{modalSize} modal</p>
    <button type="button" class="algo-btn" onclick={() => (modalSize = '')}>Close</button>
  </div>
</ModalShell>

<style>
  .up-page { padding: var(--sp-5); max-width: 60rem; margin: 0 auto; }
  .up-h { font-size: 1.1rem; font-weight: 700; color: var(--cream-ink); margin-bottom: var(--sp-4); }
  .up-h2 { font-size: var(--fs-xl); font-weight: 700; margin-bottom: var(--sp-3); }
  .up-dark { background: var(--card-bg-gradient); color: var(--algo-slate); padding: var(--sp-5); border-radius: 4px; margin-bottom: var(--sp-5); }
  .up-cream { background: var(--cream-card); color: var(--cream-text); border: 1px solid var(--cream-line); padding: var(--sp-5); border-radius: 4px; }
  .up-row { display: flex; flex-wrap: wrap; align-items: center; gap: var(--sp-4); margin-bottom: var(--sp-4); }
  .up-col { display: flex; flex-direction: column; margin-bottom: var(--sp-4); }
  .up-panel { padding: var(--sp-5); color: var(--algo-slate); }
</style>
