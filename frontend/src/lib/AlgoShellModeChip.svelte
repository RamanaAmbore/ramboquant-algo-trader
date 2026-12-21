<script>
  import NavCombobox from '$lib/NavCombobox.svelte';
  // `demo` renders ONLY the DEMO session badge (shares the .algo-mode-badge
  // pill CSS with the mode trigger below); otherwise the mode combobox.
  let {
    demo = false, demoTitle = '',
    mode = undefined, selectable = [], directToggle = false, degraded = false,
    modeError = '', modeColor = {}, displayLabel = (m) => m,
    onopen = undefined, onpick = undefined, onTriggerClick = (toggle) => toggle(),
  } = $props();
</script>

{#if demo}
  <span class="algo-mode-badge algo-mode-demo" title={demoTitle}>DEMO</span>
{:else}
  <div class="mode-combo-wrap">
    <NavCombobox prefix="mode" minWidth="7rem"
                 items={selectable.map(m => ({ value: m, label: m.toUpperCase(), color: modeColor[m] ?? '#94a3b8', active: mode === m }))}
                 {onopen}
                 {onpick}>
      {#snippet trigger({ toggle, open })}
        <button class="algo-mode-badge mode-trigger {degraded ? 'mode-badge-degraded' : ''}"
                data-mode={mode ?? 'live'}
                data-pill-action={directToggle ? 'toggle' : (selectable.length > 0 ? 'menu' : 'none')}
                onclick={() => onTriggerClick(toggle)}
                aria-haspopup={!directToggle && selectable.length > 0 ? 'listbox' : undefined}
                aria-expanded={!directToggle && selectable.length > 0 ? open : undefined}
                title={directToggle
                  ? (mode === 'halt'
                      ? 'Live trading is locked — click to switch to LIVE.'
                      : 'Kill switch — click to lock out every live agent action immediately. No orders, no broker calls.')
                  : (selectable.length > 0 ? 'Click to change execution mode' : 'Execution mode (read-only for your role)')}>
          {displayLabel(mode ?? 'live')}
          {#if !directToggle && selectable.length > 0}
            <svg width="8" height="8" viewBox="0 0 10 6" fill="none" class="mode-trigger-caret">
              <path d="M1 1l4 4 4-4" stroke="currentColor" stroke-width="1.5"
                    stroke-linecap="round" stroke-linejoin="round"/>
            </svg>
          {/if}
        </button>
      {/snippet}
    </NavCombobox>
    <!-- Dropdown itself renders ONCE, consolidated below (outside
         the responsive lg:/mobile split). -->
    {#if modeError}<span class="mode-combo-error">{modeError}</span>{/if}
  </div>
{/if}

<style>
  /* Back-to-investor-site link — amber-pill emphasis on dark, mirroring
     the gold-pill "Algo Site" button on the public side. Both context-
     switch buttons carry equal visual weight; the operator never has
     to hunt for the way back. */
  /* Mode badges — env-aware short word labels (DEMO / PAPER / SIM).
     Sit in the navbar so they stay visible regardless of scroll;
     the existing full-width banners under the nav still surface
     scenario / chase detail. The badges are the at-a-glance "are
     we in fake-money land right now?" indicator on every algo
     page. Pill-shaped (rounded ends) instead of circles since
     the labels are 3-5 characters. */
  /* Outlined-pill style — subtle tinted bg with bright text + matching
     dot accent. Dot pulses (not the whole pill) so a recruiter glance
     catches the indicator without the loud full-badge throb the
     earlier solid-fill version had. Same shape + sizing across all
     three modes; only the colour changes. */
  .algo-mode-badge {
    display: inline-flex;
    align-items: center;
    gap: 0.4rem;
    height: 1.4rem;
    padding: 0 0.6rem;
    border-radius: 9999px;
    font-family: var(--font-numeric);
    font-size: var(--fs-md);
    font-weight: 800;
    letter-spacing: 0.10em;
    line-height: 1;
    flex: 0 0 auto;
    margin-right: 0.35rem;
    border: 1.5px solid currentColor;
  }


  /* LIVE gets a halo so it reads as the urgent / pay-attention pill
     even at a glance — matches the live-banner-pulse rhythm. */
  .algo-mode-badge[data-mode='live'] {
    box-shadow: 0 0 8px var(--algo-red-45);
  }


  .algo-mode-badge::before {
    content: '';
    width: 0.4rem;
    height: 0.4rem;
    border-radius: 9999px;
    background: currentColor;
    box-shadow: 0 0 6px currentColor;
    animation: algo-mode-dot 2s ease-in-out infinite;
  }


  .algo-mode-demo   { color: var(--algo-violet); background: rgba(192,132,252,0.10); }


  @media (prefers-reduced-motion: reduce) {
    .algo-mode-badge::before { animation: none; }
  }


  /* ── Execution-mode combobox ─────────────────────────────────────────── */
  .mode-combo-wrap {
    position: relative;
    display: inline-flex;
    flex-direction: column;
    align-items: flex-end;
    margin-right: 0.3rem;
    flex-shrink: 0;
  }


  /* Mode trigger — the chip IS the dropdown button. Picks up colour from
     data-mode attribute so it reads as the current mode at a glance.
     Extends .algo-mode-badge (defined above) with cursor + caret. */
  .mode-trigger {
    cursor: pointer;
    padding: 0 0.5rem;
    gap: 0.3rem;
    outline: none;
    transition: filter 0.08s;
  }


  .mode-trigger:hover  { filter: brightness(1.2); }


  .mode-trigger:active { filter: brightness(0.85); }


  .mode-trigger-caret  { flex-shrink: 0; opacity: 0.7; pointer-events: none; }


  /* Pill-merge fix — `data-pill-action='none'` is the fully-inert case
     (a non-designated prod viewer, or any read-only session with
     nothing to pick): the click is already a no-op in script (see
     `_onModeTriggerClick()`), this just stops the pointer cursor and
     hover/active brightness shift from implying the pill is
     clickable. `'toggle'` (designated direct LIVE<->HALT) and `'menu'`
     (dev's dropdown trigger) both keep the normal affordance above. */
  .mode-trigger[data-pill-action='none'] {
    cursor: default;
  }


  .mode-trigger[data-pill-action='none']:hover,
  .mode-trigger[data-pill-action='none']:active {
    filter: none;
  }


  /* Per-mode colour override via data-mode attribute so the trigger
     matches the colour scheme previously applied via inline style. */
  .algo-mode-badge[data-mode='idle']   { color:var(--algo-dim); background:rgba(148,163,184,0.10);  border-color:rgba(148,163,184,0.45); }


  .algo-mode-badge[data-mode='paper']  { color:var(--c-sky); background:var(--algo-sky-10);  border-color:var(--c-sky); }


  /* LIVE: red palette — see MODE_COLOR comment. Heavier fill alpha
     than the safer modes so the pill reads as ALARMED on a glance. */
  .algo-mode-badge[data-mode='live']   { color:var(--c-short); background:var(--c-short-22); border-color:var(--c-short); }


  .algo-mode-badge[data-mode='shadow'] { color:var(--algo-orange); background:rgba(251,146,60,0.10);  border-color:var(--algo-orange); }


  /* SIM uses green — matches REPLAY and CLAUDE.md spec: "SIM/REPLAY green". */
  .algo-mode-badge[data-mode='sim']    { color:var(--c-long); background:var(--c-long-10);  border-color:var(--c-long); }


  .algo-mode-badge[data-mode='replay'] { color:var(--c-long); background:var(--c-long-10);  border-color:var(--c-long); }


  /* HALT (Sprint 4, D1) — slate-on-near-black with a red outline, so
     it reads as "stopped" without being confusable with LIVE's own
     solid-red "danger, real money" treatment. The one merged mode pill
     (`.mode-trigger`) picks this up via the same data-mode attribute
     whenever `$executionMode === 'halt'` — the standalone toggle button
     that used to also read this rule was removed in the pill-merge fix
     (2026-12). */
  .algo-mode-badge[data-mode='halt']   { color:var(--algo-slate); background:#1e293b; border-color:var(--c-short); }


  /* Mode-pill/connectivity visual link (iteration 3) — the mode badge
     and the broker connectivity chip stay separate (independent failure
     info, deliberately not merged — see _modeBadgeDegraded's own
     comment at its computation site), but the mode badge takes a
     warning OUTLINE whenever broker connectivity isn't fully healthy.
     Amber (--c-action), CLAUDE.md's "action" palette token — distinct
     from the badge's own per-mode fill/border colour above, which is
     untouched. Outline only, so it layers over any data-mode colour
     without changing the badge's text or background. */
  .mode-badge-degraded {
    outline: 2px solid var(--c-action);
    outline-offset: 1px;
  }


  /* Standalone `.algo-halt-toggle` kill-switch button REMOVED
     (pill-merge fix, 2026-12) — it used to render beside the mode chip
     on prod and could show "LOCK" on screen at the SAME time as this
     badge during a halt (a real duplicate-text bug). The merged
     `.mode-trigger` pill above now owns the LIVE<->HALT toggle
     directly for a designated operator; its hover/active affordance
     and [data-mode='halt'] colour come from the existing
     `.mode-trigger`/`.algo-mode-badge[data-mode='halt']` rules, so no
     replacement CSS is needed here. */

  /* Dropdown overlay/list/item styles live in NavCombobox.svelte. */
  .mode-combo-error {
    position: absolute;
    top: calc(100% + 4px);
    right: 0;
    background: var(--algo-red-12);
    border: 1px solid var(--algo-red-45);
    color: var(--c-short);
    font-family: var(--font-numeric);
    font-size: var(--fs-sm);
    padding: 0.2rem 0.5rem;
    border-radius: 4px;
    white-space: nowrap;
    z-index: var(--z-popover-top);
  }
  @media (max-width: 640px) {
    /* Mobile-only: LIVE/HALT mode badge text crowded the hamburger menu
       for space (operator). Matches `.broker-chip`'s own font-size
       (--fs-sm) at this breakpoint rather than the desktop --fs-md
       (set on the base .algo-mode-badge rule, which is unchanged). */
    .algo-mode-badge {
      font-size: var(--fs-sm);
    }
  }

</style>
