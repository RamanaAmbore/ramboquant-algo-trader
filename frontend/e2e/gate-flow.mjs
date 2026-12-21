// Orchestration of the post-main-pass phase of the Playwright gate, with injected runners so it is
// unit-testable without Playwright. Policy (2026-12-21, perf): base verdicts come FIRST per spec;
// a non-strict spec that FAILS AT BASE can only be preexisting, so its solo retries are skipped.
// Specs that pass at base (or whose base is unavailable / absent at base) and strict specs still get
// the full solo retry, so rigor for anything that could block a push is unchanged.
import { runPool } from './gate-resources.mjs';

/**
 * @param {object} a
 * @param {string[]} a.firstFailed   specs that failed the main pass
 * @param {Set<string>} a.strict
 * @param {Set<string>} a.newSpecs   specs absent at base (never measured at base)
 * @param {Record<string,string>} a.cachedBase  { spec: 'pass'|'fail' } for this base commit
 * @param {(spec:string)=>Promise<'pass'|'fail'|'unavailable'>} a.measureBase  solo base measurement of one spec
 * @param {(spec:string, slot:number)=>Promise<'recovered'|'failed'>} a.retryOne  solo full-timeout retries on the change
 * @param {number} a.retrySlots
 * @param {number} a.baseSlots
 * @param {boolean} [a.retries=true]  false = reclassify mode (base only, no retries)
 */
export async function runGateFlow({ firstFailed, strict = new Set(), newSpecs = new Set(), cachedBase = {}, measureBase, retryOne, retrySlots, baseSlots, retries = true }) {
  const verdict = new Map(); const waiters = new Map();
  const settle = (spec, v) => { verdict.set(spec, v); for (const w of waiters.get(spec) || []) w(v); };
  const baseOf = (spec) => new Promise((res) => (verdict.has(spec) ? res(verdict.get(spec)) : waiters.set(spec, [...(waiters.get(spec) || []), res])));
  const needBase = []; const fresh = {}; const unavailable = [];
  for (const s of firstFailed) {
    if (newSpecs.has(s)) continue;
    if (cachedBase[s]) settle(s, cachedBase[s]); else needBase.push(s);
  }
  const basePool = runPool(needBase, baseSlots, async (spec) => {
    let v; try { v = await measureBase(spec); } catch { v = 'unavailable'; }
    if (v === 'unavailable') unavailable.push(spec); else fresh[spec] = v;
    settle(spec, v);
  });
  const failed = []; const flakyRecovered = []; const skippedAtBase = [];
  if (retries) {
    await runPool(firstFailed, retrySlots, async (spec, slot) => {
      if (!newSpecs.has(spec)) {
        const v = await baseOf(spec);
        if (v === 'fail' && !strict.has(spec)) { skippedAtBase.push(spec); failed.push(spec); return; }
      }
      (await retryOne(spec, slot) === 'recovered' ? flakyRecovered : failed).push(spec);
    });
  }
  await basePool;
  return { failed: failed.sort(), flakyRecovered: flakyRecovered.sort(), skippedAtBase: skippedAtBase.sort(), freshBase: fresh, baseUnavailable: unavailable };
}
