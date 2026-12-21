<script>
  let { onDismiss } = $props();
</script>

<div class="demo-banner" role="status">
  <span class="demo-banner-text">
    <strong>Demo mode</strong> — live market data · paper trades only · no real orders
  </span>
  <button onclick={onDismiss} class="demo-banner-close" aria-label="Dismiss">×</button>
</div>

<style>
  /* Demo banner — between ImpersonationBanner and <main>, outside algo-content.
     Full-width sibling so it spans the viewport regardless of algo-content padding. */
  .demo-banner {
    position: fixed;
    top: 3rem;
    left: 0;
    right: 0;
    z-index: var(--z-subnav);
    height: 2rem;
    box-sizing: border-box;
    display: flex;
    align-items: center;
    justify-content: space-between;
    gap: 0.75rem;
    padding: 0 0.75rem;
    background: rgba(15, 23, 42, 0.97);
    border-bottom: 1px solid var(--slate-30);
    font-family: var(--font-numeric);
    font-size: var(--fs-md);
  }


  .demo-banner-text { color: rgba(148, 163, 184, 0.85); flex: 1; }


  .demo-banner-text strong { color: var(--c-action); font-weight: 700; }


  .demo-banner-close {
    flex-shrink: 0;
    background: none;
    border: none;
    color: rgba(148, 163, 184, 0.50);
    cursor: pointer;
    font-size: 1rem;
    line-height: 1;
    padding: 0 0.15rem;
    transition: color 0.1s;
  }


  .demo-banner-close:hover { color: rgba(148, 163, 184, 0.90); }


  /* Coarse-pointer tap target: 44px hit area without changing layout (pseudo-element). */
  @media (hover: none) {
    .demo-banner-close { position: relative; }
    /* 44px wide, but only as tall as the 2rem banner so the hit area never spills onto the page header below. */
    .demo-banner-close::after { content: ''; position: absolute; left: 50%; top: 50%; width: 44px; height: 2rem; transform: translate(-50%, -50%); }
  }


  /* Demo banner — shift below ps-strip when active */
  :global(.algo-viewport:has(.ps-strip)) .demo-banner {
    top: calc(3rem + 1.5rem);
  }
</style>
