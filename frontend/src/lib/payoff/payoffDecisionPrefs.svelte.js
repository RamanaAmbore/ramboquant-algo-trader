// Payoff decision chips (1σ/2σ band, Capture levels): default OFF, persisted.
const KEY = 'rbq.payoff.decision.v1';

function load() {
  try {
    const o = JSON.parse(globalThis.localStorage?.getItem(KEY) ?? '{}');
    return { sigma: o?.sigma === true, capture: o?.capture === true };
  } catch { return { sigma: false, capture: false }; }
}

export const decisionPrefs = $state(load());

/** @param {'sigma'|'capture'} k */
export function toggleDecisionPref(k) {
  decisionPrefs[k] = !decisionPrefs[k];
  try { globalThis.localStorage?.setItem(KEY, JSON.stringify({ sigma: decisionPrefs.sigma, capture: decisionPrefs.capture })); } catch { /* quota / private mode */ }
}
