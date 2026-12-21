<script>
  // What-if days-to-expiry slider shell of OptionsPayoff.svelte. Pure render:
  // the slider state, the debounce and the what-if math all stay in the
  // parent, which passes the value and the two handlers in.

  /**
   * @type {{
   *   refreshing: boolean, _dteIsWhatIf: boolean, _dteSliderValue: number, _dteMax: number,
   *   _resetDte: () => void, _onDteSliderInput: (e: Event) => void,
   * }}
   */
  let { refreshing, _dteIsWhatIf, _dteSliderValue, _dteMax, _resetDte, _onDteSliderInput } = $props();
</script>

  <div class="payoff-dte-shell">
    <div class="payoff-dte-header">
      <span class="payoff-dte-title">Days to Expiry (DTE)</span>
      <!-- Refresh spinner (2026-12, operator: "when slider changes,
           the payoff chart should show some kind of indication...
           rotating circle like refresh process is on") — same SVG
           + global `rbq-spin` keyframe CardHeader.svelte's own
           spinner uses (app.css), so a drag's in-flight re-fetch
           looks identical to every other loading indicator in the
           app, not a one-off invention.
           Placed BEFORE the mode pill (2026-12 follow-up, operator:
           "move the circle before the pill for slider so that it
           does not shift the pill whenever it is displayed") —
           the mode pill carries `margin-left:auto`, which pushes
           ITSELF (and consumes all space before it) to the row's
           far right. With the spinner living AFTER the pill, its
           conditional presence changed how much trailing content
           the auto-margin had to clear, visibly shifting the pill
           left/right each time the spinner toggled. With the
           spinner BEFORE the pill instead, nothing ever follows
           the auto-margined pill, so it stays pinned to the exact
           same right-edge position regardless of whether the
           spinner is showing.

           ALWAYS rendered now, never `{#if refreshing}` (2026-12
           follow-up #2, operator: "I don't want reset to shift when
           spinner shows. I want spinner to have reserved space and
           then reset button.") — the reset button sits right after
           this span, with no auto-margin of its own, so it has no
           equivalent protection: a conditionally-rendered spinner
           shifted the RESET button left/right exactly the way it
           used to shift the pill. Reserving the spinner's layout
           space at all times (`visibility: hidden` when idle,
           never `display: none`/`{#if}`) fixes the reset button's
           position the same way putting the spinner before the
           pill fixed the pill's. -->
      <span class="payoff-dte-spin" class:payoff-dte-spin-idle={!refreshing} aria-hidden="true">
        <svg viewBox="0 0 16 16" width="11" height="11">
          <circle cx="8" cy="8" r="5.5"
            fill="none" stroke="currentColor" stroke-width="2"
            stroke-linecap="round"
            stroke-dasharray="9 30" />
        </svg>
      </span>
      <!-- Reset-to-actual-DTE (2026-12, operator: "add reset button
           before the pill after spinner to reset it to actual dte").
           Only rendered while genuinely in what-if mode — there is
           nothing to reset back to once the slider is already at the
           real/live DTE. Sits between the spinner and the mode pill;
           the pill's own `margin-left: auto` still pins it to the
           row's far right regardless of whether this button is
           present, so its conditional rendering can't shift the pill
           (same reasoning already documented above for the spinner). -->
      {#if _dteIsWhatIf}
        <button type="button" class="payoff-dte-reset"
                aria-label="Reset to actual days to expiry"
                title="Reset to actual DTE"
                onclick={_resetDte}>reset</button>
      {/if}
      {#if _dteIsWhatIf}
        <span class="payoff-dte-mode payoff-dte-mode-whatif">WHAT-IF · {_dteSliderValue} DTE</span>
      {:else}
        <span class="payoff-dte-mode payoff-dte-mode-live">LIVE · {_dteSliderValue} DTE</span>
      {/if}
    </div>
    <input type="range" class="payoff-dte-slider"
           min="0" max={_dteMax} step="1"
           value={_dteSliderValue}
           oninput={_onDteSliderInput}
           aria-label="What-if days to expiry — simulate time decay" />
  </div>

<style>
  /* What-if DTE slider — reuses ReplayScrubber.svelte's own `.rs-shell`
     visual language (dark translucent shell, uppercase slate title,
     amber accent-color on the range input, pill-shaped mode badge) so
     the control reads as the same "scrub/what-if" family across the
     app, rather than a one-off look. */
  .payoff-dte-shell {
    background: rgba(15, 25, 45, 0.55);
    border: 1px solid var(--slate-18);
    border-radius: 4px;
    padding: 0.4rem 0.6rem;
    margin: 0.4rem 0 0.3rem;
    width: 100%;
    box-sizing: border-box;
  }
  .payoff-dte-header {
    display: flex;
    align-items: center;
    gap: 0.55rem;
    margin-bottom: 0.3rem;
    font-family: var(--font-numeric);
    font-size: var(--fs-sm);
  }
  .payoff-dte-title {
    color: var(--algo-slate);
    text-transform: uppercase;
    letter-spacing: 0.06em;
    font-weight: 700;
  }
  /* Inline reset-to-actual-DTE button — same monospace/uppercase/amber
     "reset" language as `.payoff-reset` (the zoom-reset button above),
     sized to sit inline in the header row rather than absolutely
     positioned on the canvas. */
  .payoff-dte-reset {
    font-family: monospace;
    font-size: var(--fs-xs);
    text-transform: uppercase;
    letter-spacing: 0.04em;
    padding: 1px 6px;
    border-radius: 2px;
    border: 1px solid var(--algo-amber-45);
    background: var(--algo-amber-10);
    color: var(--c-action);
    cursor: pointer;
  }
  .payoff-dte-reset:hover {
    background: var(--algo-amber-20);
    border-color: var(--algo-amber-65);
  }
  .payoff-dte-mode {
    margin-left: auto;
    font-size: var(--fs-xs);
    font-weight: 800;
    letter-spacing: 0.06em;
    padding: 0.08rem 0.4rem;
    border-radius: 999px;
    font-variant-numeric: tabular-nums;
  }
  .payoff-dte-mode-live {
    background: var(--algo-green-15);
    border: 1px solid var(--algo-green-45);
    color: var(--c-long);
  }
  .payoff-dte-mode-whatif {
    background: var(--algo-amber-15);
    border: 1px solid var(--algo-amber-45);
    color: var(--c-action);
  }
  /* Same spin animation CardHeader.svelte's own spinner uses — `rbq-spin`
     is a global keyframe (app.css), shared rather than redefined, so
     every loading indicator in the app rotates identically. */
  .payoff-dte-spin {
    display: inline-flex;
    color: var(--algo-slate);
    animation: rbq-spin 0.9s linear infinite;
  }
  /* Idle state reserves the exact same layout box (`visibility: hidden`,
     never `display: none`) so the reset button and mode pill after it
     never shift when the spinner toggles on/off — see the render-site
     comment above. Animation is paused too, not just hidden, so an idle
     spinner costs nothing. */
  .payoff-dte-spin-idle {
    visibility: hidden;
    animation-play-state: paused;
  }
  .payoff-dte-slider {
    width: 100%;
    /* Shorter than ReplayScrubber's own 1rem (2026-12, operator: "the
       slider color looks good. but too dominating") — same accent hue,
       smaller track/thumb footprint so it reads as a secondary control
       beneath the already-colourful chart rather than competing with it. */
    height: 0.6rem;
    margin: 0;
    /* Amber toned down from the original full-strength accent (operator,
       2026-12-15: "close to scroll color, similar but less intense"; then
       "too light, a little brighter"; then "a little brighter" again) —
       rests at 85% (scrollbar thumb is 55%), full amber while in use so it
       stays discoverable. Tokens, not a literal, so it tracks the palette. */
    accent-color: var(--algo-amber-85);
  }
  .payoff-dte-slider:hover,
  .payoff-dte-slider:active,
  .payoff-dte-slider:focus-visible {
    accent-color: var(--algo-amber);
  }
</style>
