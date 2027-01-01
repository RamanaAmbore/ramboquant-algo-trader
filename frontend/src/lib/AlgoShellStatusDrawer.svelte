<script>
  import CloseIcon from '$lib/icons/CloseIcon.svelte';
  import ChaseCard from '$lib/order/ChaseCard.svelte';
  import { chaseDrawerOpen } from '$lib/stores';
  let {
    activeCount = $bindable(0),
    realActiveCount = $bindable(0),
    loadError = $bindable(null),
  } = $props();
</script>

{#if $chaseDrawerOpen}
  <div class="chd-backdrop" role="presentation"
       onclick={() => { chaseDrawerOpen.set(false); }}></div>
{/if}
<div class="chd-drawer" class:chd-drawer-open={$chaseDrawerOpen}
     role="dialog" aria-modal="true" aria-label="Active chases"
     aria-hidden={!$chaseDrawerOpen}>
  <div class="chd-header">
    <span class="chd-title">Active Chases</span>
    <button class="chd-close" onclick={() => { chaseDrawerOpen.set(false); }} aria-label="Close">
      <CloseIcon size="sm" px={14} strokeWidth={1.8} />
    </button>
  </div>
  <div class="chd-body">
    {#if loadError}
      <div class="chd-error">Chase status unavailable</div>
    {:else if activeCount === 0}
      <div class="chd-empty">No active chases</div>
    {/if}
    <ChaseCard compact={false} headless={!$chaseDrawerOpen}
               bind:activeCount={activeCount}
               bind:realActiveCount={realActiveCount}
               bind:loadError={loadError} />
  </div>
</div>

<style>
  /* Chase chip removed (2026-10-23 relocation) — trigger moved to a
     long-press/right-click gesture on the per-page Order button
     (PageHeaderActions.svelte); its indicator dot + CSS now live there. */

  /* ── Chase live-status drawer (2026-10-23) ──────────────────────────
     Right-edge slide-in panel wrapping a single persistent ChaseCard
     instance — see the template comment above the markup for the full
     mount/visibility design. Visually mirrors OrderTimelineDrawer's own
     `.otd-*` shell (same backdrop dim, same slide animation) but is a
     separate, local style block — OrderTimelineDrawer.svelte's scoped
     CSS isn't reachable here, and (per the fix's own scope) that
     component is left completely unchanged for OrderBook's per-order
     timeline view. */
  .chd-backdrop {
    position: fixed;
    inset: 0;
    z-index: var(--z-drawer);
    background: rgba(8, 12, 20, 0.42);
  }


  .chd-drawer {
    position: fixed;
    top: 0;
    right: 0;
    bottom: 0;
    z-index: calc(var(--z-drawer) + 1);
    width: min(400px, 100vw);
    background: var(--algo-bg-elev2);
    border-left: 1px solid var(--algo-amber-border-soft);
    display: flex;
    flex-direction: column;
    box-shadow: -4px 0 24px rgba(0, 0, 0, 0.6);
    /* Mounted unconditionally (not {#if}) so the inner ChaseCard never
       remounts/re-polls — visibility is purely this transform/opacity
       toggle, not DOM presence. */
    transform: translateX(100%);
    opacity: 0;
    visibility: hidden;
    pointer-events: none;
    transition: transform 0.18s ease-out, opacity 0.18s ease-out, visibility 0.18s;
  }


  .chd-drawer-open {
    transform: translateX(0);
    opacity: 1;
    visibility: visible;
    pointer-events: auto;
  }


  @media (prefers-reduced-motion: reduce) {
    .chd-drawer { transition: none; }
  }


  .chd-header {
    display: flex;
    align-items: center;
    justify-content: space-between;
    padding: 0.6rem 0.85rem;
    border-bottom: 1px solid var(--algo-amber-20);
    background: var(--algo-bg-elev1);
    flex-shrink: 0;
  }


  .chd-title {
    font-family: var(--font-numeric);
    font-size: var(--fs-lg);
    font-weight: 700;
    color: var(--c-action);
    letter-spacing: 0.06em;
    text-transform: uppercase;
  }


  .chd-close {
    background: var(--close-btn-neutral-bg);
    border: none;
    cursor: pointer;
    color: var(--text-lo);
    padding: 0.15rem;
    border-radius: 3px;
    display: flex;
    align-items: center;
    transition: color 0.08s, background 0.08s;
    outline: none;
  }


  .chd-close:hover { color: var(--c-short); background: var(--close-btn-neutral-bg-hover); }


  /* Coarse-pointer tap target: 44px hit area without changing layout (pseudo-element). */
  @media (hover: none) {
    .chd-close { position: relative; }
    .chd-close::after { content: ''; position: absolute; left: 50%; top: 50%; width: 44px; height: 44px; transform: translate(-50%, -50%); }
  }


  .chd-body {
    flex: 1;
    overflow-y: auto;
    padding: 0.5rem;
    scrollbar-width: thin;
    scrollbar-color: var(--algo-amber-35) transparent;
  }


  /* Shell owns the empty/error state explicitly — ChaseCard itself stays
     silent (renders nothing) when it has zero chases/pending/draft rows,
     which would otherwise leave this drawer looking blank. */
  .chd-empty {
    font-family: var(--font-numeric);
    font-size: var(--fs-md);
    color: var(--text-muted);
    text-align: center;
    padding: 2rem 1rem;
  }


  .chd-error {
    font-family: var(--font-numeric);
    font-size: var(--fs-sm);
    font-weight: 700;
    color: var(--c-short);
    text-align: center;
    padding: 0.6rem 1rem;
  }
</style>
