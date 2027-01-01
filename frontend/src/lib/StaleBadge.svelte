<script>
  /**
   * StaleBadge - the ONE stale indicator: a small amber `S@HH:MM` pill (S in a
   * circle, then the IST time of the oldest last-good capture among the stale
   * feeds). Mounted immediately before the header button group
   * (CardHeader `.ch-right`, PageHeaderActions `.pha-wrap`). Reasons come only
   * from data/staleSignal.js and nothing renders while every market is closed.
   * Hover / tap opens the shared InfoHint popup listing each stale item.
   *
   * Mobile (<600px): the slot takes no flex width and the pill overlaps the
   * title / timestamp (solid background, --z-popover), so the button group
   * never wraps or moves. It never covers a button: `_shift` moves its right
   * edge to the left edge of the Refresh button that precedes `.pha-wrap`.
   */
  import { POLL_MEDIUM_MS } from '$lib/data/cadence.js';
  import { onMount } from 'svelte';
  import InfoHint from '$lib/InfoHint.svelte';
  import { visibleInterval } from '$lib/stores';
  import { startTickStalenessWatch } from '$lib/data/tickStaleness.svelte.js';
  import { page } from '$app/stores';
  import { staleExtras, staleReasons, buildStaleView, anyMarketOpen, scopeForPath } from '$lib/data/staleSignal.js';

  // scope = explicit STALE_SCOPES key, or 'page' to follow the current route.
  let { scope = 'page', id = 'stale' } = $props();
  const _scope = $derived(scope === 'page' ? scopeForPath($page.url.pathname) : scope);

  // Re-evaluate the market gate periodically (not reactive on its own).
  let _tick = $state(0);
  onMount(() => {
    startTickStalenessWatch();
    return visibleInterval(() => { _tick += 1; }, POLL_MEDIUM_MS);
  });

  const view = $derived.by(() => {
    void _tick;
    return buildStaleView(staleReasons(_scope, $staleExtras), anyMarketOpen());
  });
  let open = $state(false);
  let slot = $state(/** @type {HTMLElement | undefined} */ (undefined));
  let _shift = $state(0);
  // px from this slot to the left edge of the nearest header action buttons on its left
  // (Refresh, Record, ...), so the pill overlaps only title / timestamp text (0 = none).
  function _measureShift() {
    const row = slot?.closest('.page-header, .page-header-actions')?.parentElement ?? slot?.closest('.page-header');
    if (!slot || !row) { _shift = 0; return; }
    const me = slot.getBoundingClientRect();
    let left = me.left;
    for (const b of row.querySelectorAll('button:not(.ats-group)')) {
      const r = b.getBoundingClientRect();
      if (r.width && r.right <= me.left + 1 && r.right >= me.left - 160 && r.bottom > me.top - 4 && r.top < me.bottom + 4) left = Math.min(left, r.left);
    }
    _shift = Math.max(0, Math.round(me.left - left));
  }
  $effect(() => {
    void _tick;
    if (!slot) return;
    _measureShift();
    const t = setTimeout(_measureShift, 400); // action buttons mount after the first paint
    addEventListener('resize', _measureShift);
    return () => { clearTimeout(t); removeEventListener('resize', _measureShift); };
  });
  let anchor = $state(/** @type {HTMLElement | undefined} */ (undefined));
  const esc = (/** @type {string} */ s) => s.replace(/&/g, '&amp;').replace(/</g, '&lt;');
</script>

{#if view}
  <span class="sb-slot" bind:this={slot} style:--sb-shift={_shift + 'px'}>
    <span class="sb" data-testid="stale-badge" data-reasons={view.keys} role="button" tabindex="0" aria-expanded={open}
          bind:this={anchor}
          onclick={() => { open = !open; }}
          onkeydown={(e) => { if (e.key === 'Enter' || e.key === ' ') { e.preventDefault(); open = !open; } }}>
      <span class="sb-s" aria-hidden="true">S</span><span class="sb-t">@{view.label.slice(2)}</span>
      <InfoHint popup hideButton id={'stale-hint-' + id} {anchor} bind:open panel title="Stale data"
        text={view.lines.map(esc).join('<br>')} />
    </span>
  </span>
{/if}

<style>
  .sb-slot { display: inline-flex; align-items: center; position: relative; flex-shrink: 0; }
  .sb {
    display: inline-flex;
    align-items: center;
    gap: 0.25rem;
    padding: 0.08rem 0.35rem 0.08rem 0.15rem;
    border-radius: var(--radius-pill);
    font-size: var(--fs-xs);
    font-weight: 700;
    letter-spacing: 0.02em;
    font-family: var(--font-numeric);
    font-variant-numeric: tabular-nums;
    white-space: nowrap;
    color: var(--c-action);
    background-color: var(--algo-bg-elev2);
    background-image: linear-gradient(var(--algo-amber-12), var(--algo-amber-12));
    border: 1px solid var(--algo-amber-40);
    cursor: pointer;
  }
  .sb-s {
    display: inline-flex;
    align-items: center;
    justify-content: center;
    width: 1em;
    height: 1em;
    border-radius: var(--radius-round);
    border: 1px solid var(--algo-amber-40);
    font-size: var(--fs-2xs);
    line-height: 1;
  }
  @media (max-width: 600px) {
    .sb-slot { width: 0; overflow: visible; }
    .sb { position: absolute; right: calc(0.15rem + var(--sb-shift, 0px)); top: 50%; transform: translateY(-50%); z-index: var(--z-popover); }
  }
</style>
