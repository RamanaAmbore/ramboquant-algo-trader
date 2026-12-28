/**
 * Exchange-schedule form logic for /admin/settings (#144).
 *
 * Gates are matched by NAME on the backend, and a date row replaces the whole
 * gate (docs/features/market-status.md), so gate names and exchange lists come
 * from the loaded DEFAULT rows, never from a list typed into the page.
 */
import registry from '$lib/generated/exchanges.json';

/** Live gate names, used only when the table has no default rows. */
export const LIVE_GATES = ['NON-MCX', 'MCX', 'CURRENCY'];

const FALLBACK_EXCHANGES = /** @type {Record<string,string[]>} */ ({
  'NON-MCX': registry.all_exchanges.filter((e) => !registry.commodity_exchanges.includes(e)),
  MCX: registry.commodity_exchanges,
  CURRENCY: registry.currency_hours_exchanges,
});

const _defaults = (/** @type {any[]} */ rows, /** @type {string} */ gate) =>
  rows.filter((r) => r.date == null && r.gate === gate);

/** @param {any[]} rows @returns {string[]} */
export function gateNames(rows) {
  const names = [...new Set(rows.filter((r) => r.date == null).map((r) => r.gate))];
  return names.length ? names : [...LIVE_GATES];
}

/** Every exchange of the gate. @param {any[]} rows @param {string} gate @returns {string[]} */
export function gateExchanges(rows, gate) {
  const found = [...new Set(_defaults(rows, gate).flatMap((r) => r.exchanges || []))];
  return found.length ? found : [...(FALLBACK_EXCHANGES[gate] || [])];
}

/** Exchanges of the gate that keep the CURRENCY gate's hours. */
export function currencyMembers(/** @type {string} */ gate, /** @type {string[]} */ exchanges) {
  if (gate === 'CURRENCY') return [];
  return exchanges.filter((e) => registry.currency_hours_exchanges.includes(e));
}

/**
 * The exchanges a new override ticks: only those the gate owns. A gate's row may
 * also list currency exchanges (NON-MCX lists CDS), which follow CURRENCY hours.
 * @param {any[]} rows @param {string} gate @param {boolean} override
 */
export function defaultTicks(rows, gate, override) {
  const all = gateExchanges(rows, gate);
  const borrowed = override ? currencyMembers(gate, all) : [];
  return all.filter((e) => !borrowed.includes(e));
}

/** A blank form: a new date override, or a new recurring default session. */
export function newScheduleForm(/** @type {any[]} */ rows, /** @type {boolean} */ override) {
  const gate = gateNames(rows)[0];
  return {
    gate, exchanges: defaultTicks(rows, gate, override), override,
    date: null, weekdays: null, session_name: override ? 'closed' : '',
    is_open: !override, open_time: null, close_time: null,
    snapshot_time: null, snapshot_reset_time: null, reason: null,
  };
}

/** The API decodes times as HH:MM:SS only; a time input gives HH:MM. */
const _time = (/** @type {string|null|undefined} */ t) =>
  !t ? null : t.length === 5 ? `${t}:00` : t;

/**
 * Body for POST (create) and PUT (full replace).
 * @param {any} form @param {any[]} rows
 */
export function toScheduleDto(form, rows) {
  const date = form.date || null;
  let weekdays = null;
  if (!date) {
    weekdays = form.id != null
      ? form.weekdays
      : (_defaults(rows, form.gate).find((r) => r.weekdays?.length)?.weekdays ?? [0, 1, 2, 3, 4]);
  }
  return {
    gate: form.gate,
    exchanges: form.exchanges,
    date,
    weekdays,
    session_name: (form.session_name || '').trim() || 'regular',
    is_open: form.is_open,
    open_time: form.is_open ? _time(form.open_time) : null,
    close_time: form.is_open ? _time(form.close_time) : null,
    snapshot_time: _time(form.snapshot_time),
    snapshot_reset_time: _time(form.snapshot_reset_time),
    reason: form.reason || null,
  };
}

/** Message for a form that must not be sent, else null. */
export function scheduleFormError(/** @type {any} */ form) {
  if (form.override && !form.date) return 'Pick a date for the override';
  if (!form.exchanges.length) return 'Tick at least one exchange';
  if (form.date && form.is_open && !(form.open_time && form.close_time)) {
    return 'Set open and close times';
  }
  return null;
}
