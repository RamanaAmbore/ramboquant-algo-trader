// State logic for the what-if DTE slider's refresh spinner. The spinner
// must show ONLY while a refresh that the operator's own slider move (or
// reset) triggered is pending / in flight, never on the routine periodic
// strategy refresh. Pure reducer so it is unit-testable.
//
// state: { pending: boolean, saw: boolean }
//   pending - a slider-triggered refresh has been armed and not yet settled
//   saw     - `refreshing` has been observed true since arming
// events:
//   { type: 'arm' }                     - slider input / reset
//   { type: 'refreshing', value: bool } - the parent's in-flight signal
//   { type: 'timeout' }                 - no request ever started (no-op move)

/** Grace window before an armed spinner gives up if no request ever starts. */
export const DTE_SPIN_GRACE_MS = 1500;

/** @type {{pending: boolean, saw: boolean}} */
export const DTE_SPIN_IDLE = { pending: false, saw: false };

/**
 * @param {{pending:boolean, saw:boolean}} state
 * @param {{type:'arm'}|{type:'timeout'}|{type:'refreshing', value:boolean}} ev
 */
export function dteSpinReduce(state, ev) {
  if (ev.type === 'arm') return { pending: true, saw: false };
  if (!state.pending) return state;
  if (ev.type === 'timeout') return state.saw ? state : DTE_SPIN_IDLE;
  if (ev.type === 'refreshing') {
    if (ev.value) return state.saw ? state : { pending: true, saw: true };
    return state.saw ? DTE_SPIN_IDLE : state;
  }
  return state;
}
