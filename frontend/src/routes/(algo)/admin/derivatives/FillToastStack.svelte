<script>
  // FillToastStack — fixed top-right order-completion toasts. Extracted
  // verbatim from derivatives/+page.svelte (no behaviour change); the toast
  // list and dismiss handler stay owned by the page.
  import { formatSymbol } from '$lib/data/decomposeSymbol';

  /** @type {{ toasts: any[], onDismiss: (id: number) => void }} */
  let { toasts, onDismiss } = $props();
</script>

<!-- Order-completion toast stack — fixed top-right, non-blocking.
     Pointer-events: auto only on the toasts themselves so the
     surrounding screen (chain, drafts table, OrderTicket modal that
     might still be open) stays fully interactive. Each toast shows
     mode + side + qty + symbol + price + order_id + status; auto-
     dismisses after 5 s with the option to dismiss earlier via ×. -->
{#if toasts.length > 0}
  <div class="order-toast-stack" aria-live="polite" aria-atomic="false">
    {#each toasts as t (t.id)}
      <div class="order-toast order-toast-{t.status.toLowerCase()}"
           role="status">
        <div class="order-toast-head">
          <span class="order-toast-mode order-toast-mode-{t.mode.toLowerCase()}">{t.mode}</span>
          <span class="order-toast-status">{t.status}</span>
          <button type="button" class="order-toast-close"
                  aria-label="Dismiss"
                  onclick={() => onDismiss(t.id)}>×</button>
        </div>
        <div class="order-toast-body">
          <span class="order-toast-side order-toast-side-{t.side.toLowerCase()}">{t.side}</span>
          <span class="order-toast-qty">{t.qty}</span>
          <span class="order-toast-sym">{formatSymbol(t.symbol)}</span>
          <span class="order-toast-px">{t.price}</span>
        </div>
        <div class="order-toast-foot">
          <span class="order-toast-oid">#{t.orderId}</span>
        </div>
      </div>
    {/each}
  </div>
{/if}

<style>
  /* ── Order-completion toast stack ─────────────────────────────────
     Fixed top-right, pointer-events: none on the wrapper so the
     chain + drafts behind the toasts stay clickable. Individual
     toasts are pointer-events: auto so × can be clicked.
     Slide-in from the right + auto-dismiss after 5 s. */
  .order-toast-stack {
    position: fixed;
    top: 4.5rem;     /* clears the navbar + any mode banners */
    right: 1rem;
    z-index: 50;
    display: flex;
    flex-direction: column;
    gap: 0.5rem;
    pointer-events: none;
    max-width: 22rem;
  }
  @media (max-width: 640px) {
    .order-toast-stack {
      top: 4rem;
      right: 0.5rem;
      left: 0.5rem;
      max-width: none;
    }
  }
  .order-toast {
    pointer-events: auto;
    background: rgba(13,21,38,0.96);
    border: 1px solid rgba(167,139,250,0.55);
    border-left: 3px solid var(--algo-ai);
    border-radius: 0.35rem;
    padding: 0.45rem 0.65rem 0.4rem;
    box-shadow: 0 6px 18px var(--black-45);
    font-family: var(--font-numeric);
    color: var(--text-hi);
    animation: order-toast-in 180ms ease-out;
  }
  @keyframes order-toast-in {
    from { transform: translateX(120%); opacity: 0; }
    to   { transform: translateX(0);    opacity: 1; }
  }
  /* Per-status accent — overrides the default violet for filled /
     unfilled / rejected outcomes so the operator catches errors at
     a glance without reading the text. */
  .order-toast-filled   { border-left-color: var(--c-long); border-color: var(--algo-green-border); }
  .order-toast-unfilled { border-left-color: var(--c-short); border-color: var(--algo-red-border); }
  .order-toast-rejected { border-left-color: var(--c-short); border-color: var(--algo-red-border); }

  .order-toast-head {
    display: flex; align-items: center; gap: 0.45rem;
    font-size: var(--fs-xs);
    letter-spacing: 0.08em;
    text-transform: uppercase;
    color: var(--algo-slate);
    opacity: 0.85;
    margin-bottom: 0.25rem;
  }
  .order-toast-mode {
    padding: 0.05rem 0.4rem;
    border-radius: 0.2rem;
    font-weight: 700;
    background: rgba(167,139,250,0.14);
    color: var(--algo-ai);
    border: 1px solid rgba(167,139,250,0.55);
  }
  .order-toast-mode-paper { background: var(--algo-sky-bg);  color: var(--algo-sky); border-color: var(--algo-sky-border); }
  .order-toast-mode-live  { background: var(--algo-red-18); color: var(--algo-red-text-bright); border-color: var(--algo-red-text-dim); }
  /* FILL toast — emerald, fired when a position_filled ws event lands.
     Either replaces an in-flight placement toast (updates its status to
     FILLED in place) or pushes fresh when the fill came from an algo
     path the operator didn't manually place. */
  .order-toast-mode-fill  { background: var(--algo-green-18);  color: var(--c-long); border-color: var(--algo-green-text-dim); }
  .order-toast-status { font-weight: 600; }
  .order-toast-close {
    margin-left: auto;
    width: 1.2rem; height: 1.2rem;
    background: transparent;
    border: 0;
    /* A3 (2026-09 audit) — stale rgba(200,216,240,α); alpha preserved. */
    color: color-mix(in srgb, var(--algo-slate) 70%, transparent);
    cursor: pointer;
    font-size: var(--fs-xl);
    line-height: 1;
    border-radius: 0.2rem;
    padding: 0;
  }
  .order-toast-close:hover { color: #fff; background: var(--white-08); }

  .order-toast-body {
    display: flex; align-items: baseline; gap: 0.4rem;
    font-size: var(--fs-lg);
    font-weight: 700;
  }
  .order-toast-side-buy  { color: var(--c-long); }
  .order-toast-side-sell { color: var(--c-short); }
  .order-toast-qty { color: var(--c-action); }
  .order-toast-sym { color: var(--text-hi); }
  .order-toast-px  { color: var(--algo-slate); opacity: 0.9; }

  .order-toast-foot {
    margin-top: 0.2rem;
    font-size: var(--fs-xs);
    /* A3 (2026-09 audit) — was rgba(200,216,240,0.55); same alpha as the
       .cell-muted token, so reused directly. */
    color: var(--algo-slate-muted);
  }
  .order-toast-oid { font-family: var(--font-numeric); }
  @media (prefers-reduced-motion: reduce) {
    .order-toast { animation: none; }
  }
</style>
