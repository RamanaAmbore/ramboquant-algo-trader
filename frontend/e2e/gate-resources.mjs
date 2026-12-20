// Pure resource sizing for the Playwright gate. No I/O: the runner passes os.cpus().length,
// os.totalmem(), os.loadavg()[0], the spec count and process.env.
//
//   workers    Playwright workers for the first pass (and base run share)
//   retrySlots concurrent solo-retry slots (each = its own vite server on its own port)
//   baseSlots  Playwright workers for the base-commit comparison run (runs alongside retries)
//
// Sizing: workers ~ usable cores / 2 (vite + chromium are both CPU hungry), bounded by memory
// (~1 GB per worker incl. vite + chromium, 2 GB reserved for the OS), by a hard cap and by spec count.
// Usable cores = cores - ceil(load1) so an already busy machine gets headroom.
// Missing/NaN inputs fall back to the historical 3 workers. Env overrides win and are validated
// (positive integers only; invalid values are ignored and reported in `warnings`).
export const FALLBACK_WORKERS = 3;
export const MAX_WORKERS = 12;
export const GB = 1024 ** 3;
export const MEM_PER_WORKER_GB = 1;
export const MEM_RESERVE_GB = 2;

const posInt = (v) => {
  if (v === undefined || v === null || v === '') return null;
  const n = Number(v);
  return Number.isInteger(n) && n >= 1 ? n : NaN;
};
const finitePos = (v) => typeof v === 'number' && Number.isFinite(v) && v > 0;
const clamp = (n, lo, hi) => Math.max(lo, Math.min(hi, n));

/**
 * @typedef {object} PlanInput
 * @property {number} [cores]
 * @property {number} [totalMemBytes]
 * @property {number} [loadAvg1]
 * @property {number} [specCount]
 * @property {Record<string, string | undefined>} [env]
 */
/** @param {PlanInput} [input] */
export function planResources({ cores, totalMemBytes, loadAvg1, specCount, env = {} } = {}) {
  const warnings = [];
  const cnt = Number.isFinite(specCount) && specCount >= 1 ? Math.floor(specCount) : Infinity;
  const ov = (name) => {
    const n = posInt(env[name]);
    if (Number.isNaN(n)) { warnings.push(`${name}=${env[name]} ignored (need a positive integer)`); return null; }
    return n;
  };
  const oWorkers = ov('E2E_WORKERS');
  const oMax = ov('E2E_MAX_PARALLEL');
  const oRetry = ov('E2E_RETRY_SLOTS');

  let workers; let memSlots = Infinity;
  if (finitePos(cores) && finitePos(totalMemBytes)) {
    const load = Number.isFinite(loadAvg1) && loadAvg1 > 0 ? Math.ceil(loadAvg1) : 0;
    const usable = Math.max(1, Math.floor(cores) - load);
    const byCpu = Math.floor(usable / 2);
    memSlots = Math.floor((totalMemBytes / GB - MEM_RESERVE_GB) / MEM_PER_WORKER_GB);
    workers = Math.min(byCpu, memSlots);
  } else {
    workers = FALLBACK_WORKERS;
  }
  const cap = Math.min(MAX_WORKERS, oMax ?? MAX_WORKERS);
  workers = clamp(workers, 1, Math.max(1, cap));
  if (oWorkers) workers = oWorkers; // explicit override wins over sizing and cap
  workers = Math.max(1, Math.min(workers, cnt));

  // Each retry slot is a full vite server + 1 chromium (~1 GB), run concurrently with the base run.
  let retrySlots = oRetry ?? clamp(Math.ceil(workers / 2), 1, 6);
  if (!oRetry && Number.isFinite(memSlots)) retrySlots = clamp(retrySlots, 1, Math.max(1, Math.floor(memSlots / 2)));
  if (oMax && retrySlots > oMax) retrySlots = oMax;
  const baseSlots = Math.max(1, Math.floor(workers / 2));
  return { workers, retrySlots, baseSlots, warnings };
}

/** Run `fn(item, slotIndex)` over items with at most `slots` in flight; each slot keeps its own index. */
export async function runPool(items, slots, fn) {
  const queue = [...items]; const out = [];
  const lanes = Array.from({ length: Math.max(1, Math.min(slots, items.length || 1)) }, async (_, slot) => {
    while (queue.length) { const it = queue.shift(); out.push(await fn(it, slot)); }
  });
  await Promise.all(lanes);
  return out;
}
