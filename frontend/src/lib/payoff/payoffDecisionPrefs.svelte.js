// Payoff decision chips: 1σ/2σ band default ON, Capture levels default OFF; persisted (v2 resets the old all-off default).
const KEY = 'rbq.payoff.decision.v2';

function load() {
  try {
    const o = JSON.parse(globalThis.localStorage?.getItem(KEY) ?? '{}');
    return { sigma: o?.sigma !== false, capture: o?.capture === true };
  } catch { return { sigma: true, capture: false }; }
}

export const decisionPrefs = $state(load());

/** @param {'sigma'|'capture'} k */
export function toggleDecisionPref(k) {
  decisionPrefs[k] = !decisionPrefs[k];
  try { globalThis.localStorage?.setItem(KEY, JSON.stringify({ sigma: decisionPrefs.sigma, capture: decisionPrefs.capture })); } catch { /* quota / private mode */ }
}
