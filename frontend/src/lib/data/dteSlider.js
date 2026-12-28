// dteSlider.js — pure helpers for the Payoff chart's what-if
// days-to-expiry slider (OptionsPayoff.svelte's `.payoff-dte-shell`
// control). Kept out of the component so the default/max/reset-
// detection math is unit-testable without mounting Svelte or a DOM,
// same reasoning the rest of this directory's pure data helpers use.
//
// Whole-day granularity by design (plan's own rationale, confirmed no
// objection on review): a trading "what if N days pass" mental model
// is naturally day-granular, even though the `dte` prop itself is
// fractional (intraday decay). `dte == null` (no strategy loaded yet,
// or no DTE on the response) propagates as `null` throughout so a
// caller can hide the slider instead of rendering a fabricated "0 DTE"
// default.

/**
 * Default slider position for a given (possibly fractional) DTE — the
 * nearest whole day, clamped to >= 0.
 * @param {number|null|undefined} dte
 * @returns {number|null}
 */
export function defaultDteSliderValue(dte) {
  if (dte == null || !Number.isFinite(dte)) return null;
  return Math.max(0, Math.round(dte));
}

/**
 * Slider's upper bound — the whole day at/above the real DTE, so the
 * rounded default above is always reachable on the track.
 * @param {number|null|undefined} dte
 * @returns {number|null}
 */
export function dteSliderMax(dte) {
  if (dte == null || !Number.isFinite(dte)) return null;
  return Math.max(0, Math.ceil(dte));
}

/**
 * True once the slider's own range spans at least one whole day.
 * Below that (well under 24h left — e.g. expiry-day afternoon) a
 * [0, 0] range offers no meaningful "what-if" position, so the caller
 * should hide the control entirely rather than render an inert slider.
 * @param {number|null|undefined} dte
 * @returns {boolean}
 */
export function hasDteSliderRange(dte) {
  const max = dteSliderMax(dte);
  return max != null && max >= 1;
}

/**
 * Translates a just-released slider value into the `as_of_days`
 * request value. Returns `null` (→ real DTE, a complete backend
 * no-op) exactly when the slider has been moved back to its own
 * default position — "reset" is a consequence of this equality check,
 * never a separately-coded branch.
 * @param {number} value
 * @param {number|null|undefined} dte
 * @returns {number|null}
 */
export function resolveAsOfDaysForChange(value, dte) {
  const def = defaultDteSliderValue(dte);
  if (def != null && value === def) return null;
  return value;
}

/**
 * Resolves the slider's own DISPLAYED position from the caller's
 * committed `asOfDays` (controlled-prop value; `null` = default/real
 * DTE) and the current `dte`. Mirrors `resolveAsOfDaysForChange`'s
 * null convention in reverse, so a round trip through both functions
 * is idempotent at the default position.
 * @param {number|null|undefined} asOfDays
 * @param {number|null|undefined} dte
 * @returns {number}
 */
export function resolveSliderDisplayValue(asOfDays, dte) {
  if (asOfDays != null) return asOfDays;
  return defaultDteSliderValue(dte) ?? 0;
}

/**
 * Vertical offset for the Today curve. At the real DTE it is the broker-matched
 * `liveOffset` (realised P&L plus market-minus-model calibration). In what-if the
 * calibration has no meaning and is dropped, but realised P&L stays: the Today
 * curve gets the SAME `expiryOffset` as the Exp curve, so they coincide at 0 DTE.
 * @param {number|null|undefined} asOfDays
 * @param {number} liveOffset
 * @param {number} expiryOffset
 * @returns {number}
 */
export function todayCurveOffset(asOfDays, liveOffset, expiryOffset) {
  return asOfDays == null ? liveOffset : expiryOffset;
}
