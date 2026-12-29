/** HELD order rows: which id releases them, and a signal so every held view reloads together. */
import { writable } from 'svelte/store';

/** Bumped after any release or cancel. */
export const heldChanged = writable(0);
export const notifyHeldChanged = () => heldChanged.update((n) => n + 1);

/**
 * AlgoOrder id of a HELD row, else null. Broker rows carry it as `_algoId`,
 * algo rows as `id`.
 * @param {any} order
 */
export function heldRowId(order) {
  if (String(order?.status || '').toUpperCase() !== 'HELD') return null;
  const id = Number(order?._algoId ?? order?.id);
  return Number.isInteger(id) && id > 0 ? id : null;
}
