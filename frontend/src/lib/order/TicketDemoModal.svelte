<script>
  /**
   * TicketDemoModal — anonymous-visitor "Demo mode" explainer opened from the
   * ticket's amber Submit (Demo) button. Presentational: parent owns `open`.
   */
  import ModalShell from '$lib/ModalShell.svelte';

  let { open, onClose } = $props();
</script>

<!-- Demo-mode submit modal — opens FROM INSIDE the order ticket (always
     embedded in SymbolPanel, itself at --z-command = 10500), so it needs
     its own tier above that: --z-modal-in-command = 10900 (app.css z-index
     scale, tier 5). Was a hardcoded zIndex={300} — invisible behind the
     order modal (2026-09-30 stacking-defect audit, Wave A). -->
<ModalShell
  {open}
  {onClose}
  ariaLabel="Demo mode"
  zIndex="var(--z-modal-in-command)"
>
  <div class="ot-demo-modal" role="presentation"
       onkeydown={(e) => e.stopPropagation()}>
    <button type="button" class="ot-demo-close" aria-label="Close"
            onclick={() => onClose()}>×</button>
    <h3 id="ot-demo-title" class="ot-demo-title">Demo mode</h3>
    <p class="ot-demo-body">
      You're viewing the live RamboQuant terminal as an anonymous
      visitor. Order placement is intentionally disabled so you can
      explore every surface — the UI, derivatives analytics,
      simulator, agents — without touching real broker accounts.
    </p>
    <p class="ot-demo-body">
      The Submit affordance stays visible so the trading workflow is
      complete to read. To place real orders you'd need a signed-in
      <code>trader</code> or <code>admin</code> role with assigned
      broker accounts.
    </p>
    <div class="ot-demo-cta">
      <button type="button" class="ot-demo-btn ot-demo-btn-primary"
              onclick={() => onClose()}>Got it</button>
    </div>
  </div>
</ModalShell>

<style>
  /* Demo-mode "you can't submit" modal — fires when an anonymous demo
     visitor clicks the (amber) Submit button. Modal sits ABOVE the
     OrderTicket (z=110 vs ticket z~50). Same visual language as
     TourModal so modal types feel like one family. */
  .ot-demo-modal {
    position: relative;
    max-width: 26rem;
    width: 100%;
    background: linear-gradient(180deg, #0f172a 0%, #131c33 100%);
    border: 1px solid var(--algo-amber-50);
    border-radius: 6px;
    padding: 1.2rem 1.3rem 1rem;
    color: var(--algo-slate);
    font-family: ui-sans-serif, system-ui, -apple-system, sans-serif;
    /* --modal-frame-ring (app.css, 2026-10-31, operator: "add some kind
       border decoration, to show the modal") — unified ring, same as
       every other modal in the app. */
    outline: var(--modal-frame-ring);
    outline-offset: -2px;
  }
  .ot-demo-close {
    position: absolute; top: 0.55rem; right: 0.7rem;
    width: 1.5rem; height: 1.5rem;
    border: none; background: var(--close-btn-neutral-bg);
    color: var(--algo-dim); font-size: 1.2rem; cursor: pointer; line-height: 1;
    border-radius: 3px;
    transition: background 0.1s, color 0.1s;
  }
  .ot-demo-close:hover { background: var(--close-btn-neutral-bg-hover); color: var(--c-action); }
  .ot-demo-title {
    margin: 0 0 0.55rem;
    font-size: var(--fs-xl);
    font-weight: 800;
    color: var(--c-action);
  }
  .ot-demo-body {
    margin: 0 0 0.7rem;
    font-size: var(--fs-lg);
    line-height: 1.5;
    color: var(--algo-slate);
  }
  .ot-demo-body code {
    background: var(--c-info-14);
    border: 1px solid var(--algo-cyan-border-soft);
    border-radius: 3px;
    padding: 0 0.25rem;
    color: var(--algo-cyan-text);
    font-size: var(--fs-md);
  }
  .ot-demo-cta {
    display: flex; gap: 0.5rem; justify-content: flex-start;
    margin-top: 0.85rem;
    padding-top: 0.7rem;
    border-top: 1px solid var(--slate-18);
  }
  .ot-demo-btn {
    padding: 0.38rem 0.85rem;
    border-radius: 4px;
    font-size: var(--fs-md);
    font-weight: 700;
    letter-spacing: 0.02em;
    cursor: pointer;
    text-decoration: none;
    font-family: inherit;
    transition: background 0.1s, color 0.1s, border-color 0.1s;
  }
  .ot-demo-btn-primary {
    background: var(--algo-amber-20);
    border: 1px solid var(--algo-amber-65);
    color: var(--c-action);
  }
  .ot-demo-btn-primary:hover {
    background: var(--algo-amber-35);
    border-color: var(--algo-amber-90);
    color: #fcd34d;
  }
</style>
