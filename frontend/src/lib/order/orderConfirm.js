// The server refuses a repeated or wide-spread manual order until the person
// confirms (409 `needs_confirmation`). Every place/release call in api.js runs
// through `confirmedSend`, so no screen can skip the dialog.
// The dialog is loaded on demand: api.js is imported by node tests.
let _modal = null;

async function _ask(/** @type {string[]} */ lines) {
  if (!_modal) {
    const [{ mount, tick }, { default: ConfirmModal }] = await Promise.all(
      [import('svelte'), import('$lib/ConfirmModal.svelte')]);
    // Above every surface an order is sent from (ticket, drawer, full-screen card).
    _modal = mount(ConfirmModal, { target: document.body, props: { zIndex: 'var(--z-confirm-over-drawer)' } });
    await tick();
  }
  return _modal.ask({
    title: 'Confirm order',   // the message renders as HTML
    message: lines.map((l) => String(l).replace(/&/g, '&amp;').replace(/</g, '&lt;')).join('<br><br>'),
    confirmLabel: 'Place order', cancelLabel: 'Do not place', danger: true,
  });
}

/**
 * Call `send(flags)`; on a confirmation refusal show one dialog listing every
 * warning and resend with the matching confirm flags.
 * @param {(flags: Record<string, boolean>) => Promise<any>} send
 * @param {(lines: string[]) => Promise<boolean>} [ask]
 */
export async function confirmedSend(send, ask = _ask) {
  /** @type {Record<string, boolean>} */
  const flags = {};
  for (;;) {
    try {
      return await send(flags);
    } catch (e) {
      const extra = /** @type {any} */ (e)?.extra;
      const needs = (extra?.needs_confirmation || []).filter((k) => !flags[`confirm_${k}`]);
      if (!needs.length) throw e;
      if (!await ask(extra.lines || [])) throw new Error('Order not placed: not confirmed.');
      for (const k of needs) flags[`confirm_${k}`] = true;
    }
  }
}
