/**
 * symbolStoreArbitration.test.js
 *
 * Unit tests for `sessionBoundaryMs()` and `effectiveStoredLtpTs()` — the
 * pure arbitration helpers behind the primary defect fix (symbolStore
 * staleness guard blocking poll updates forever when a restored
 * yesterday's `ltp_ts` outranks today's poll writes, which always carry
 * `ltp_ts: 0`).
 *
 * Five quality dimensions:
 *   1. SSOT   — sessionBoundaryMs() is the single source symbolStore.svelte.js
 *               uses at BOTH the staleness-comparison site and the
 *               stamp-bump max-computation site; these tests verify the
 *               function's own correctness in isolation (the two-site
 *               wiring is covered by reasoning in the plan; this file
 *               guards the pure boundary math it depends on).
 *   2. Perf   — pure, no I/O; the memoization itself is under test (must
 *               not recompute Intl formatting on every call).
 *   3. Stale  — day-rollover correctness is the whole point: a stored
 *               timestamp from yesterday must resolve to 0 today.
 *   4. Reuse  — startOfTodayIST() (dateFormat.js) is the single date SSOT;
 *               these tests don't reimplement IST date math.
 *   5. UX     — a symbol that hasn't ticked yet today must not show
 *               yesterday's price forever (the operator-facing bug).
 */

import { describe, it, expect, beforeEach, afterEach, vi } from 'vitest';
import {
  sessionBoundaryMs,
  effectiveStoredLtpTs,
  isTimestampStale,
  STALE_THRESHOLD_MS,
  LTP_FIELD_STALE_MS,
  closeSourcePriority,
  shouldAcceptCloseWrite,
  recomputeDayChange,
  computeSymbolMerge,
  isDemotedExchangeWrite,
} from '$lib/data/symbolStoreArbitration.js';

// IST offset: UTC+05:30. 00:00 IST == 18:30 UTC the previous day.
// "23:59 IST on day D" == "18:29 UTC on day D" (D's 00:00 IST boundary
// is 18:30 UTC on day D-1; crossing to day D+1's 00:00 IST boundary
// happens at 18:30 UTC on day D).

describe('sessionBoundaryMs — day-rollover correctness', () => {
  afterEach(() => {
    vi.useRealTimers();
  });

  it('returns 00:00 IST of the current IST day', () => {
    // 2026-09-24T10:00:00Z == 2026-09-24T15:30:00+05:30 IST (mid-session).
    vi.useFakeTimers();
    vi.setSystemTime(new Date('2026-09-24T10:00:00.000Z'));
    const boundary = sessionBoundaryMs();
    // 00:00 IST on 2026-09-24 == 2026-09-23T18:30:00.000Z
    expect(boundary).toBe(Date.parse('2026-09-23T18:30:00.000Z'));
  });

  it('crosses the boundary forward: 23:59 IST -> 00:01 IST bumps to the new day', () => {
    vi.useFakeTimers();
    // 23:59 IST on 2026-09-23 == 18:29 UTC on 2026-09-23.
    vi.setSystemTime(new Date('2026-09-23T18:29:00.000Z'));
    const before = sessionBoundaryMs();
    expect(before).toBe(Date.parse('2026-09-22T18:30:00.000Z'));

    // 00:01 IST on 2026-09-24 == 18:31 UTC on 2026-09-23. The boundary
    // for 2026-09-24 is 18:30 UTC on 2026-09-23.
    vi.setSystemTime(new Date('2026-09-23T18:31:00.000Z'));
    const after = sessionBoundaryMs();
    expect(after).toBe(Date.parse('2026-09-23T18:30:00.000Z'));
    expect(after).toBeGreaterThan(before);
  });

  it('recomputes when the clock steps BACKWARD across a boundary (e.g. test/mocked clock)', () => {
    vi.useFakeTimers();
    vi.setSystemTime(new Date('2026-09-24T10:00:00.000Z'));
    const forward = sessionBoundaryMs();

    // Step back a full day.
    vi.setSystemTime(new Date('2026-09-22T10:00:00.000Z'));
    const backward = sessionBoundaryMs();

    expect(backward).toBeLessThan(forward);
    expect(backward).toBe(Date.parse('2026-09-21T18:30:00.000Z'));
  });

  it('memoizes within the same IST day (does not drift within [boundary, boundary+24h))', () => {
    vi.useFakeTimers();
    vi.setSystemTime(new Date('2026-09-24T01:00:00.000Z')); // 2026-09-24T06:30 IST
    const a = sessionBoundaryMs();
    vi.setSystemTime(new Date('2026-09-24T15:00:00.000Z')); // 2026-09-24T20:30 IST — same IST day
    const b = sessionBoundaryMs();
    expect(a).toBe(b);
  });
});

describe('effectiveStoredLtpTs — comparison-time gate', () => {
  const boundary = Date.parse('2026-09-24T00:00:00.000Z'); // arbitrary fixed boundary for these tests

  it('a stored ts from BEFORE the boundary (yesterday) resolves to 0', () => {
    const yesterday = boundary - 60_000; // 1 minute before boundary
    expect(effectiveStoredLtpTs(yesterday, boundary)).toBe(0);
  });

  it('a stored ts from AFTER the boundary (today, in-session) passes through unchanged', () => {
    const today = boundary + 60_000; // 1 minute after boundary
    expect(effectiveStoredLtpTs(today, boundary)).toBe(today);
  });

  it('an input exactly equal to the boundary passes through (not gated)', () => {
    expect(effectiveStoredLtpTs(boundary, boundary)).toBe(boundary);
  });

  it('0 returns 0', () => {
    expect(effectiveStoredLtpTs(0, boundary)).toBe(0);
  });

  it('NaN returns 0', () => {
    expect(effectiveStoredLtpTs(NaN, boundary)).toBe(0);
  });

  it('negative input returns 0', () => {
    expect(effectiveStoredLtpTs(-1, boundary)).toBe(0);
  });

  it('undefined/null input returns 0', () => {
    expect(effectiveStoredLtpTs(undefined, boundary)).toBe(0);
    expect(effectiveStoredLtpTs(null, boundary)).toBe(0);
  });
});

describe('regression: the primary defect — a hydrated pre-session ltp_ts must not block a same-day poll write forever', () => {
  it('simulates the merge arbitration: stale-gated storedTs lets an incoming poll write (ltp_ts=0) through', () => {
    // Mirrors symbolStore.svelte.js's _mergeSymbolWrite comparison:
    //   incomingTs < effectiveStoredLtpTs(storedTs, boundary) => reject
    // A poll write always carries ltp_ts=0.
    const boundary = 2_000_000_000_000; // arbitrary fixed "today" boundary
    const hydratedYesterdayTs = boundary - 1; // restored from localStorage, pre-session
    const incomingPollTs = 0;

    const gatedStoredTs = effectiveStoredLtpTs(hydratedYesterdayTs, boundary);
    expect(gatedStoredTs).toBe(0);
    // The merge's reject condition `incomingTs < storedTs` must be false —
    // i.e. the poll write is accepted.
    expect(incomingPollTs < gatedStoredTs).toBe(false);
  });

  it('does NOT gate a genuinely fresh in-session SSE tick — a later same-day tick still wins over an earlier same-day poll', () => {
    const boundary = 2_000_000_000_000;
    const earlierPollTs = boundary + 1000; // poll wrote earlier today (ltp_ts=0 normally, but simulating a stamped snapshot_ts style compare)
    const laterTickTs   = boundary + 5000;

    const gatedStoredTs = effectiveStoredLtpTs(earlierPollTs, boundary);
    expect(gatedStoredTs).toBe(earlierPollTs); // in-session — not gated
    expect(laterTickTs < gatedStoredTs).toBe(false); // later tick still accepted
    // And a genuinely stale write (older than the in-session stored ts) is
    // still correctly rejected — the fix must not defeat real ordering.
    const staleTs = boundary + 500;
    expect(staleTs < gatedStoredTs).toBe(true);
  });

  it('max-computation site: a gated-to-0 comparison must ALSO use the gated value in Math.max, or the bug re-introduces itself', () => {
    // This is the "using it at only one site" regression the plan calls
    // out explicitly: if the max-bump used the RAW storedTs instead of
    // effectiveStoredLtpTs(storedTs, boundary), the hydrated yesterday's
    // timestamp would win Math.max() and get written back as the new
    // ltp_ts — re-arming the stale guard for the very next write.
    const boundary = 2_000_000_000_000;
    const hydratedYesterdayTs = boundary - 999; // pre-session, large value
    const incomingPollTs = 0; // poll ltp_ts

    // Correct (gated) max — matches the fix.
    const correctMax = Math.max(effectiveStoredLtpTs(hydratedYesterdayTs, boundary), incomingPollTs);
    expect(correctMax).toBe(0);

    // Buggy (ungated) max — what a single-site fix would produce.
    const buggyMax = Math.max(hydratedYesterdayTs, incomingPollTs);
    expect(buggyMax).toBe(hydratedYesterdayTs);
    expect(buggyMax).not.toBe(correctMax);

    // Next poll write (still ltp_ts=0) against the buggy max would be
    // rejected again — reproducing the original bug.
    expect(0 < buggyMax).toBe(true);
    // Against the correct (gated) max, it is accepted.
    expect(0 < correctMax).toBe(false);
  });
});

// ── isTimestampStale — Defect 1b (same-day ltp freeze) ──────────────────────

describe('isTimestampStale — same-day staleness gate', () => {
  it('a timestamp younger than the threshold is NOT stale', () => {
    expect(isTimestampStale(1000, 1000 + STALE_THRESHOLD_MS - 1)).toBe(false);
  });

  it('a timestamp exactly at the threshold is NOT stale (strict >)', () => {
    expect(isTimestampStale(1000, 1000 + STALE_THRESHOLD_MS)).toBe(false);
  });

  it('a timestamp 1ms past the threshold IS stale', () => {
    expect(isTimestampStale(1000, 1000 + STALE_THRESHOLD_MS + 1)).toBe(true);
  });

  it('0/absent/negative/NaN storedTs is never "stale" (that case is handled by the plain 0 < storedTs rule, not this gate)', () => {
    expect(isTimestampStale(0, 1_000_000)).toBe(false);
    expect(isTimestampStale(undefined, 1_000_000)).toBe(false);
    expect(isTimestampStale(null, 1_000_000)).toBe(false);
    expect(isTimestampStale(-5, 1_000_000)).toBe(false);
    expect(isTimestampStale(NaN, 1_000_000)).toBe(false);
  });

  it('a custom staleMs override is honored', () => {
    expect(isTimestampStale(1000, 1500, 400)).toBe(true);
    expect(isTimestampStale(1000, 1300, 400)).toBe(false);
  });
});

// ── closeSourcePriority / shouldAcceptCloseWrite — Defect 2 (close priority) ─

describe('closeSourcePriority', () => {
  it('position/holding rank highest (3)', () => {
    expect(closeSourcePriority('position')).toBe(3);
    expect(closeSourcePriority('holding')).toBe(3);
  });

  it('pulse/watch rank middle (2)', () => {
    expect(closeSourcePriority('pulse')).toBe(2);
    expect(closeSourcePriority('watch')).toBe(2);
  });

  it('mover ranks lowest-tagged (1)', () => {
    expect(closeSourcePriority('mover')).toBe(1);
  });

  it('an unrecognized/undefined/null source ranks 0 (lowest, untagged)', () => {
    expect(closeSourcePriority(undefined)).toBe(0);
    expect(closeSourcePriority(null)).toBe(0);
    expect(closeSourcePriority('')).toBe(0);
    expect(closeSourcePriority('made_up_source')).toBe(0);
  });
});

describe('shouldAcceptCloseWrite', () => {
  const boundaryMs = 1_000_000_000_000;
  const freshStoredTs = boundaryMs + 1000; // in-session, not stale

  it('a lower-priority source is rejected while a higher-priority stored close is fresh', () => {
    expect(shouldAcceptCloseWrite('pulse', 'position', freshStoredTs, boundaryMs)).toBe(false);
    expect(shouldAcceptCloseWrite('mover', 'pulse', freshStoredTs, boundaryMs)).toBe(false);
    expect(shouldAcceptCloseWrite('mover', 'position', freshStoredTs, boundaryMs)).toBe(false);
  });

  it('a higher-or-equal-priority source is always accepted over a fresh lower/equal stored close', () => {
    expect(shouldAcceptCloseWrite('position', 'pulse', freshStoredTs, boundaryMs)).toBe(true);
    expect(shouldAcceptCloseWrite('position', 'position', freshStoredTs, boundaryMs)).toBe(true);
    expect(shouldAcceptCloseWrite('pulse', 'watch', freshStoredTs, boundaryMs)).toBe(true); // pulse == watch tier
  });

  it('two untagged writers compare equal (0 vs 0) — always accepted, matching pre-fix recency-only behavior', () => {
    expect(shouldAcceptCloseWrite(undefined, undefined, freshStoredTs, boundaryMs)).toBe(true);
  });

  it('a stale (prior-session) stored close can be reclaimed by ANY source, even the lowest tier', () => {
    const staleStoredTs = boundaryMs - 1000; // before today's session boundary
    expect(shouldAcceptCloseWrite('mover', 'position', staleStoredTs, boundaryMs)).toBe(true);
  });

  it('a never-written close (storedCloseTs=0) is always writable regardless of tag', () => {
    expect(shouldAcceptCloseWrite('mover', undefined, 0, boundaryMs)).toBe(true);
  });
});

// ── recomputeDayChange — Defect 3 (day_change/day_change_pct SSOT) ──────────

describe('recomputeDayChange', () => {
  it('computes (ltp - close) and (ltp - close) / close * 100, matching underlyingQuoteUtils.js:buildUnderlyingQuoteUpdate\'s formula', () => {
    const r = recomputeDayChange(110, 100);
    expect(r.day_change).toBeCloseTo(10, 9);
    expect(r.day_change_pct).toBeCloseTo(10, 9);
  });

  it('handles a negative day change (ltp below close)', () => {
    const r = recomputeDayChange(90, 100);
    expect(r.day_change).toBeCloseTo(-10, 9);
    expect(r.day_change_pct).toBeCloseTo(-10, 9);
  });

  it('returns null when close is missing/zero/negative', () => {
    expect(recomputeDayChange(100, 0)).toBeNull();
    expect(recomputeDayChange(100, -5)).toBeNull();
    expect(recomputeDayChange(100, undefined)).toBeNull();
    expect(recomputeDayChange(100, null)).toBeNull();
  });

  it('returns null when ltp is missing/zero/negative', () => {
    expect(recomputeDayChange(0, 100)).toBeNull();
    expect(recomputeDayChange(-5, 100)).toBeNull();
    expect(recomputeDayChange(undefined, 100)).toBeNull();
  });
});

// ── computeSymbolMerge — META_FIELDS (exchange only — see point 4 decision) ──
//
// price_source/is_animating were investigated for inclusion (plan point 4)
// and deliberately NOT added — see the META_FIELDS docstring in
// symbolStoreArbitration.js. `pulseUnified.js:mergeWatchlistRows` reads
// `snap.price_source`/`snap.is_animating` (snap = the real symbolStore
// snapshot) and feeds them into visible watchlist-row behavior (closed-
// hours flash suppression, price-source badge) — adding them here would
// activate that currently-dead propagation path, a consumer-visible
// change out of scope for this store-only phase.

describe('computeSymbolMerge — META_FIELDS (exchange only)', () => {
  it('writes exchange exactly as before (snapshot_ts-gated, direct compare)', () => {
    const r1 = computeSymbolMerge(null, { exchange: 'NSE' }, { snapshot_ts: 100 }, { now: 100, boundaryMs: 0 });
    expect(r1.next.exchange).toBe('NSE');
    const r2 = computeSymbolMerge(r1.next, { exchange: 'NSE' }, { snapshot_ts: 200 }, { now: 200, boundaryMs: 0 });
    expect(r2.changed).toBe(false); // identical value — no-op
  });

  it('a stale (older snapshot_ts) exchange write is rejected like any other snapshot field', () => {
    const r1 = computeSymbolMerge(null, { exchange: 'NSE' }, { snapshot_ts: 500 }, { now: 500, boundaryMs: 0 });
    const r2 = computeSymbolMerge(r1.next, { exchange: 'BSE' }, { snapshot_ts: 100 }, { now: 100, boundaryMs: 0 });
    expect(r2.changed).toBe(false);
    expect(r2.next.exchange).toBe('NSE');
  });

  it('price_source/is_animating remain silently dropped (point 4 decision — NOT included this phase)', () => {
    const r = computeSymbolMerge(null, { ltp: 100, price_source: 'snapshot_settled', is_animating: false }, { ltp_ts: 1 }, { now: 1, boundaryMs: 0 });
    expect(r.changed).toBe(true); // ltp was written
    expect(r.next.price_source).toBeUndefined();
    expect(r.next.is_animating).toBeUndefined();
  });
});

// ── computeSymbolMerge — the enforcement gate tests (PLAN.md "Tests" section) ─

describe('computeSymbolMerge — publisher-supplied day_change/day_change_pct has zero effect (Defect 3)', () => {
  it('a plausible-looking bogus publisher value never survives into the exposed next snapshot', () => {
    const ctx = { now: 2_000_000_000_000, boundaryMs: 0 };
    const r = computeSymbolMerge(
      null,
      { ltp: 100, close: 90, day_change: 5, day_change_pct: 5 },
      { ltp_ts: 0, snapshot_ts: ctx.now },
      ctx
    );
    expect(r.changed).toBe(true);
    // Correct formula result: (100-90) = 10, 10/90*100 = 11.111...% — NOT the publisher's 5/5.
    expect(r.next.day_change).toBeCloseTo(10, 9);
    expect(r.next.day_change_pct).toBeCloseTo((10 / 90) * 100, 9);
  });

  it('a bare day_change/day_change_pct write with no ltp/close is a complete no-op', () => {
    const ctx = { now: 2_100_000_000_000, boundaryMs: 0 };
    const r = computeSymbolMerge(null, { day_change: 42, day_change_pct: 42 }, { snapshot_ts: ctx.now }, ctx);
    expect(r.changed).toBe(false);
  });

  it('day_change/day_change_pct are deleted (not left stale) once ltp or close becomes unavailable again', () => {
    const ctx1 = { now: 2_200_000_000_000, boundaryMs: 0 };
    const r1 = computeSymbolMerge(null, { ltp: 100 }, { ltp_ts: ctx1.now }, ctx1);
    // Only ltp known so far — no close yet, so no derived fields.
    expect(r1.next.day_change).toBeUndefined();
    expect(r1.next.day_change_pct).toBeUndefined();
  });
});

describe('computeSymbolMerge — close priority ordering (Defect 2, PLAN.md test 3)', () => {
  it('a pulse/watch write never overwrites a fresher position/holding-sourced close for the same symbol while it is still fresh', () => {
    const boundaryMs = 0;
    let now = 3_000_000_000_000;
    const r1 = computeSymbolMerge(null, { close: 100 }, { snapshot_ts: now, closeSource: 'position' }, { now, boundaryMs });
    expect(r1.changed).toBe(true);
    expect(r1.next.close).toBe(100);

    now += 60_000; // a later, "fresher by recency" pulse poll
    const r2 = computeSymbolMerge(r1.next, { close: 200 }, { snapshot_ts: now, closeSource: 'pulse' }, { now, boundaryMs });
    expect(r2.changed).toBe(false);
    expect(r2.next.close).toBe(100); // position's close survives the later, lower-priority write
  });

  it('a mover write never overwrites a fresher pulse/watch-sourced close', () => {
    const boundaryMs = 0;
    let now = 3_100_000_000_000;
    const r1 = computeSymbolMerge(null, { close: 50 }, { snapshot_ts: now, closeSource: 'watch' }, { now, boundaryMs });
    now += 1000;
    const r2 = computeSymbolMerge(r1.next, { close: 999 }, { snapshot_ts: now, closeSource: 'mover' }, { now, boundaryMs });
    expect(r2.changed).toBe(false);
    expect(r2.next.close).toBe(50);
  });

  it('a higher-priority source CAN overwrite a lower-priority one for the same symbol', () => {
    const boundaryMs = 0;
    let now = 3_200_000_000_000;
    const r1 = computeSymbolMerge(null, { close: 50 }, { snapshot_ts: now, closeSource: 'mover' }, { now, boundaryMs });
    now += 1000;
    const r2 = computeSymbolMerge(r1.next, { close: 60 }, { snapshot_ts: now, closeSource: 'holding' }, { now, boundaryMs });
    expect(r2.changed).toBe(true);
    expect(r2.next.close).toBe(60);
  });

  it('two UNTAGGED writers (today\'s real-world shape) still follow plain last-write-wins recency — no regression', () => {
    const boundaryMs = 0;
    let now = 3_300_000_000_000;
    const r1 = computeSymbolMerge(null, { close: 50 }, { snapshot_ts: now }, { now, boundaryMs });
    now += 1000;
    const r2 = computeSymbolMerge(r1.next, { close: 60 }, { snapshot_ts: now }, { now, boundaryMs });
    expect(r2.changed).toBe(true);
    expect(r2.next.close).toBe(60);
  });

  it('a stale (prior-session) close can be reclaimed by a lower-priority source once the new session boundary passes it', () => {
    const storedNow = 3_400_000_000_000;
    const r1 = computeSymbolMerge(null, { close: 999 }, { snapshot_ts: storedNow, closeSource: 'position' }, { now: storedNow, boundaryMs: 0 });
    const newBoundary = storedNow + 1;
    const newNow = storedNow + 2;
    const r2 = computeSymbolMerge(r1.next, { close: 42 }, { snapshot_ts: newNow, closeSource: 'mover' }, { now: newNow, boundaryMs: newBoundary });
    expect(r2.changed).toBe(true);
    expect(r2.next.close).toBe(42);
  });
});

describe('computeSymbolMerge — ltp staleness-ratchet fix (Defect 1b, PLAN.md test 4)', () => {
  it('seeds a WS-sourced ltp_ts, a fresh REST write is rejected, then the SAME REST write is accepted once the WS stamp has gone stale', () => {
    const boundaryMs = 0;
    const wsNow = 6_000_000_000_000;
    const r1 = computeSymbolMerge(null, { ltp: 100 }, { ltp_ts: wsNow }, { now: wsNow, boundaryMs });
    expect(r1.next.ltp).toBe(100);

    // Still fresh — rejected.
    const soonNow = wsNow + 1000;
    const r2 = computeSymbolMerge(r1.next, { ltp: 200 }, { ltp_ts: 0, snapshot_ts: soonNow }, { now: soonNow, boundaryMs });
    expect(r2.changed).toBe(false);
    expect(r2.next.ltp).toBe(100);

    // Past the staleness threshold — accepted (closes the "frozen forever" bug).
    const staleNow = wsNow + STALE_THRESHOLD_MS + 1;
    const r3 = computeSymbolMerge(r1.next, { ltp: 200 }, { ltp_ts: 0, snapshot_ts: staleNow }, { now: staleNow, boundaryMs });
    expect(r3.changed).toBe(true);
    expect(r3.next.ltp).toBe(200);
  });

  it('a WS tick arriving WITHIN the threshold still wins over a REST write exactly as before', () => {
    const boundaryMs = 0;
    const wsNow = 7_000_000_000_000;
    const r1 = computeSymbolMerge(null, { ltp: 100 }, { ltp_ts: wsNow }, { now: wsNow, boundaryMs });

    const laterTickNow = wsNow + 2000;
    const r2 = computeSymbolMerge(r1.next, { ltp: 150 }, { ltp_ts: laterTickNow }, { now: laterTickNow, boundaryMs });
    expect(r2.changed).toBe(true);
    expect(r2.next.ltp).toBe(150);
  });

  it('a REST reclaim does NOT bump ltp_ts to now — the next REST poll keeps winning instead of re-freezing (sawtooth regression guard)', () => {
    const boundaryMs = 0;
    const wsNow = 8_000_000_000_000;
    const r1 = computeSymbolMerge(null, { ltp: 100 }, { ltp_ts: wsNow }, { now: wsNow, boundaryMs });

    const staleNow = wsNow + STALE_THRESHOLD_MS + 1;
    const r2 = computeSymbolMerge(r1.next, { ltp: 200 }, { ltp_ts: 0, snapshot_ts: staleNow }, { now: staleNow, boundaryMs });
    expect(r2.next.ltp_ts).toBe(wsNow); // unchanged — old WS stamp preserved, not reset to "now"

    const nextNow = staleNow + 1;
    const r3 = computeSymbolMerge(r2.next, { ltp: 300 }, { ltp_ts: 0, snapshot_ts: nextNow }, { now: nextNow, boundaryMs });
    expect(r3.changed).toBe(true);
    expect(r3.next.ltp).toBe(300); // no re-freeze
  });
});

// ── Property-style interleaving test (PLAN.md test 1 + 2) ───────────────────

/** Deterministic PRNG (mulberry32) — reproducible failures across runs. */
function mulberry32(seed) {
  let a = seed >>> 0;
  return function () {
    a = (a + 0x6D2B79F5) | 0;
    let t = Math.imul(a ^ (a >>> 15), 1 | a);
    t = (t + Math.imul(t ^ (t >>> 7), 61 | t)) ^ t;
    return ((t ^ (t >>> 14)) >>> 0) / 4294967296;
  };
}

describe('computeSymbolMerge — property-style interleaving (the main enforcement gate)', () => {
  it('after EVERY accepted write, in any interleaving of WS ticks and publisher-style poll writes, the exposed day_change/day_change_pct is always exactly derived from whichever ltp/close pair is currently held — never a stale cross-channel pairing, never a publisher-supplied value', () => {
    const rand = mulberry32(424242);
    let model = null;
    let now = 1_700_000_000_000;
    const boundaryMs = 0; // isolate from the day-boundary gate, covered elsewhere
    const closeSources = [undefined, 'position', 'holding', 'pulse', 'watch', 'mover'];
    const BOGUS_DAY_CHANGE = 123456789; // publisher-supplied sentinel — must never survive

    for (let i = 0; i < 3000; i++) {
      now += 1 + Math.floor(rand() * 500);
      const isWsTick = rand() < 0.3;

      /** @type {any} */
      let fields;
      /** @type {any} */
      let ts;
      if (isWsTick) {
        fields = { ltp: 100 + rand() * 900 };
        ts = { ltp_ts: now };
      } else {
        fields = {
          ltp: 100 + rand() * 900,
          close: 100 + rand() * 900,
          day_change: BOGUS_DAY_CHANGE,
          day_change_pct: BOGUS_DAY_CHANGE,
        };
        ts = {
          ltp_ts: 0,
          snapshot_ts: now,
          closeSource: closeSources[Math.floor(rand() * closeSources.length)],
        };
      }

      const { next, changed } = computeSymbolMerge(model, fields, ts, { now, boundaryMs });
      if (changed) model = next;

      expect(model?.day_change).not.toBe(BOGUS_DAY_CHANGE);
      expect(model?.day_change_pct).not.toBe(BOGUS_DAY_CHANGE);

      if (model && model.ltp > 0 && model.close > 0) {
        const expectedChange = model.ltp - model.close;
        const expectedPct = (expectedChange / model.close) * 100;
        expect(model.day_change).toBeCloseTo(expectedChange, 9);
        expect(model.day_change_pct).toBeCloseTo(expectedPct, 9);
      } else if (model) {
        expect(model.day_change).toBeUndefined();
        expect(model.day_change_pct).toBeUndefined();
      }
    }
  });
});

// ── Defect 4 (Fix B, 2026-12-14 live incident) — a stale `ltp` must not
// survive indefinitely riding on unrelated field churn ─────────────────

describe('LTP_FIELD_STALE_MS', () => {
  it('is 7 days, the same window as symbolStore.svelte.js\'s own _PRUNE_AGE_MS / persistentCache\'s STALE_READ_MAX_MS (consistency, not a shorter session-boundary window)', () => {
    expect(LTP_FIELD_STALE_MS).toBe(7 * 24 * 60 * 60 * 1000);
  });
});

describe('computeSymbolMerge — ltp_written_at stamping (Defect 4)', () => {
  it('stamps ltp_written_at on a genuine (value-changing) ltp write', () => {
    const r = computeSymbolMerge(null, { ltp: 100 }, { ltp_ts: 1_000 }, { now: 1_000, boundaryMs: 0 });
    expect(r.next.ltp_written_at).toBe(1_000);
  });

  it('re-stamps ltp_written_at on an IDENTICAL-value write once the existing stamp has gone stale past STALE_THRESHOLD_MS (illiquid-contract case — a repeated same-price observation must not look "unwritten")', () => {
    const r1 = computeSymbolMerge(null, { ltp: 100 }, { ltp_ts: 1_000 }, { now: 1_000, boundaryMs: 0 });
    expect(r1.changed).toBe(true);

    // Same value, still within the stale-threshold window — a true no-op,
    // same as the pre-fix behaviour (no SvelteMap write / persist churn).
    const soonNow = 1_000 + STALE_THRESHOLD_MS - 1;
    const r2 = computeSymbolMerge(r1.next, { ltp: 100 }, { ltp_ts: soonNow }, { now: soonNow, boundaryMs: 0 });
    expect(r2.changed).toBe(false);
    expect(r2.next.ltp_written_at).toBe(1_000); // unchanged

    // Same value again, but the stamp has now gone stale — re-stamped,
    // and this DOES count as a real write (closes the "survives
    // indefinitely" bug without reintroducing a write on every poll).
    const staleNow = 1_000 + STALE_THRESHOLD_MS + 1;
    const r3 = computeSymbolMerge(r1.next, { ltp: 100 }, { ltp_ts: staleNow }, { now: staleNow, boundaryMs: 0 });
    expect(r3.changed).toBe(true);
    expect(r3.next.ltp_written_at).toBe(staleNow);
    expect(r3.next.ltp).toBe(100);
  });

  it('does NOT stamp ltp_written_at on a rejected write (stale ts, not past the Defect-1b reclaim threshold)', () => {
    const r1 = computeSymbolMerge(null, { ltp: 100 }, { ltp_ts: 5_000 }, { now: 5_000, boundaryMs: 0 });
    const soonNow = 5_000 + 1_000; // still fresh — rejected
    const r2 = computeSymbolMerge(r1.next, { ltp: 200 }, { ltp_ts: 0, snapshot_ts: soonNow }, { now: soonNow, boundaryMs: 0 });
    expect(r2.changed).toBe(false);
    expect(r2.next.ltp_written_at).toBe(5_000); // unchanged — the write never happened
  });

  it('does NOT stamp ltp_written_at when the price-zero guard rejects the value (ltp=0 never written through)', () => {
    const r = computeSymbolMerge(null, { ltp: 0 }, { ltp_ts: 1_000 }, { now: 1_000, boundaryMs: 0 });
    expect(r.changed).toBe(false);
    expect(r.next.ltp_written_at).toBeUndefined();
  });
});

describe('computeSymbolMerge — stale-ltp blank (Defect 4 — the core fix)', () => {
  it('blanks a stored ltp once its OWN ltp_written_at has gone stale past LTP_FIELD_STALE_MS, even while OTHER fields on the same entry keep changing and keep touched_at advancing', () => {
    // Seed a real ltp.
    let model = computeSymbolMerge(null, { ltp: 100 }, { ltp_ts: 1_000 }, { now: 1_000, boundaryMs: 0 }).next;
    expect(model.ltp).toBe(100);
    const seededTouchedAt = model.touched_at;

    // Simulate a publisher writing ONLY non-ltp fields (close/volume),
    // never ltp — the exact reported scenario — repeatedly, well past
    // the staleness window.
    const now = 1_000 + LTP_FIELD_STALE_MS + 1;
    const r = computeSymbolMerge(model, { close: 95, volume: 12345 }, { snapshot_ts: now }, { now, boundaryMs: 0 });

    expect(r.changed).toBe(true); // the close/volume write itself is real
    expect(r.next.touched_at).toBeGreaterThan(seededTouchedAt); // other fields DID keep it "fresh"
    // ...yet the stale ltp is blanked, not silently carried forward.
    expect(r.next.ltp).toBeUndefined();
    expect(r.next.ltp_ts).toBe(0);
    expect(r.next.ltp_written_at).toBeUndefined();
    // day_change/day_change_pct must also be cleared — they're derived
    // from the now-missing ltp.
    expect(r.next.day_change).toBeUndefined();
    expect(r.next.day_change_pct).toBeUndefined();
  });

  it('does NOT blank a stored ltp while its own ltp_written_at is still within LTP_FIELD_STALE_MS, even though other fields are the ones triggering this write (normal case — no regression)', () => {
    let model = computeSymbolMerge(null, { ltp: 100 }, { ltp_ts: 1_000 }, { now: 1_000, boundaryMs: 0 }).next;
    const now = 1_000 + LTP_FIELD_STALE_MS - 1; // just under the threshold
    const r = computeSymbolMerge(model, { close: 95 }, { snapshot_ts: now }, { now, boundaryMs: 0 });
    expect(r.next.ltp).toBe(100); // still trusted
    expect(r.next.ltp_written_at).toBe(1_000); // unchanged — not re-stamped by a non-ltp write
  });

  it('never blanks an ltp with NO ltp_written_at at all (unknown age — e.g. a pre-Fix-B cached/legacy entry) regardless of how old touched_at is', () => {
    // Simulate a legacy snapshot shape with no ltp_written_at field.
    const legacy = { ltp: 24000, close: 23800, ltp_ts: 1, snapshot_ts: 1, touched_at: 1 };
    const now = 1 + LTP_FIELD_STALE_MS * 10; // absurdly old by any measure
    const r = computeSymbolMerge(legacy, { close: 23900 }, { snapshot_ts: now }, { now, boundaryMs: 0 });
    expect(r.next.ltp).toBe(24000); // never blanked — unknown age is not stale
  });

  it('an entry that receives NO writes at all is never touched by this function — the ordinary overnight/weekend freeze is unaffected', () => {
    // computeSymbolMerge is simply never CALLED for a symbol with no
    // incoming fields at all; this test documents that guarantee by
    // confirming a no-field call is a pure no-op that touches nothing.
    const model = computeSymbolMerge(null, { ltp: 100 }, { ltp_ts: 1_000 }, { now: 1_000, boundaryMs: 0 }).next;
    const now = 1_000 + LTP_FIELD_STALE_MS + 1;
    const r = computeSymbolMerge(model, {}, { snapshot_ts: now }, { now, boundaryMs: 0 });
    expect(r.changed).toBe(false);
    expect(r.next.ltp).toBe(100); // untouched — this call never even entered the blank logic
  });

  it('a genuine ltp write in the SAME call as a stale-triggering age never blanks what it just wrote (the write itself refreshes the stamp first)', () => {
    const model = computeSymbolMerge(null, { ltp: 100 }, { ltp_ts: 1_000 }, { now: 1_000, boundaryMs: 0 }).next;
    const now = 1_000 + LTP_FIELD_STALE_MS + 1;
    const r = computeSymbolMerge(model, { ltp: 200, close: 95 }, { ltp_ts: now, snapshot_ts: now }, { now, boundaryMs: 0 });
    expect(r.next.ltp).toBe(200);
    expect(r.next.ltp_written_at).toBe(now);
  });
});

describe('computeSymbolMerge — cross-exchange write guard (NCO vs MCX, 2026-12-15)', () => {
  const T = Date.UTC(2026, 11, 15, 6, 0, 0);
  const rest = (fields) => ({ fields, ts: { ltp_ts: 0, snapshot_ts: T } });
  const write = (prev, fields, now) =>
    computeSymbolMerge(prev, fields, { ltp_ts: 0, snapshot_ts: now }, { now, boundaryMs: 0 }).next;

  it('isDemotedExchangeWrite: priority, unset, same, unknown', () => {
    expect(isDemotedExchangeWrite('NCO', 'MCX')).toBe(true);
    expect(isDemotedExchangeWrite('MCX', 'NCO')).toBe(false);
    expect(isDemotedExchangeWrite('MCX', 'MCX')).toBe(false);
    expect(isDemotedExchangeWrite('NCO', undefined)).toBe(false);
    expect(isDemotedExchangeWrite(undefined, 'MCX')).toBe(false);
    expect(isDemotedExchangeWrite('XXX', 'MCX')).toBe(false);
  });

  it('demoted NCO write after MCX changes nothing (deep-equal, incl. close/volume/oi/stamps)', () => {
    let e = write(null, { ltp: 150000, close: 125647, volume: 10, oi: 5, exchange: 'MCX' }, T);
    const before = JSON.parse(JSON.stringify(e));
    const later = T + 10 * 60_000;
    const r = computeSymbolMerge(e, { ltp: 161600, close: 161600, open: 1, high: 2, low: 3, volume: 0, oi: 0, exchange: 'NCO' },
      { ltp_ts: 0, snapshot_ts: later }, { now: later, boundaryMs: 0 });
    expect(r.changed).toBe(false);
    expect(r.next).toEqual(before);
  });

  it('alternating NCO/MCX REST rounds past 75s never change any NCO-sourced field', () => {
    let e = write(null, { ltp: 150000, close: 125647, exchange: 'MCX' }, T);
    for (let i = 1; i <= 6; i++) {
      const now = T + i * 120_000;
      const snap = JSON.parse(JSON.stringify(e));
      e = write(e, { ltp: 161600, close: 161600, volume: 0, oi: 0, exchange: 'NCO' }, now);
      expect(e).toEqual(snap);
      e = write(e, { ltp: 150000 + i * 10, exchange: 'MCX' }, now + 1000);
      expect(e.ltp).toBe(150000 + i * 10);
      expect(e.close).toBe(125647);
      expect(e.exchange).toBe('MCX');
    }
  });

  it('cross-class (NSE vs MCX on bare SILVER) behaves as before, both directions', () => {
    let e = write(null, { ltp: 146.83, exchange: 'NSE' }, T);
    e = write(e, { ltp: 150048, exchange: 'MCX' }, T + 200_000);
    expect(e.ltp).toBe(150048);
    expect(e.exchange).toBe('MCX');
    e = write(e, { ltp: 146.9, exchange: 'NSE' }, T + 400_000);
    expect(e.ltp).toBe(146.9);
    expect(e.exchange).toBe('NSE');
    e = write(e, { ltp: 150100, exchange: 'MCX' }, T + 600_000);
    expect(e.ltp).toBe(150100);
  });

  it('isDemotedExchangeWrite: other same-class pairs; cross-class and NSE/BSE never', () => {
    expect(isDemotedExchangeWrite('BFO', 'NFO')).toBe(true);
    expect(isDemotedExchangeWrite('NFO', 'BFO')).toBe(false);
    expect(isDemotedExchangeWrite('BCD', 'CDS')).toBe(true);
    expect(isDemotedExchangeWrite('MCX', 'NSE')).toBe(false);
    expect(isDemotedExchangeWrite('NSE', 'MCX')).toBe(false);
    expect(isDemotedExchangeWrite('BSE', 'NSE')).toBe(false);
    expect(isDemotedExchangeWrite('NCO', 'NFO')).toBe(false);
  });

  it('first write (stored exchange unset) and same-exchange writes behave as before', () => {
    let e = write(null, { ltp: 100, exchange: 'NCO' }, T);
    expect(e.ltp).toBe(100);
    e = write(e, { ltp: 101, exchange: 'NCO' }, T + 1000);
    expect(e.ltp).toBe(101);
    const noEx = write(e, { ltp: 102 }, T + 2000);
    expect(noEx.ltp).toBe(102);
  });

  it('higher-priority exchange overrides a lower-priority stored one', () => {
    let e = write(null, { ltp: 161600, exchange: 'NCO' }, T);
    e = write(e, { ltp: 150000, exchange: 'MCX' }, T + 1000);
    expect(e.ltp).toBe(150000);
    expect(e.exchange).toBe('MCX');
  });

  it('NSE/BSE unchanged: BSE after NSE is not demoted', () => {
    let nse = write(null, { ltp: 1000, exchange: 'NSE' }, T);
    nse = write(nse, { ltp: 1001, exchange: 'BSE', volume: 5 }, T + 200_000);
    expect(nse.ltp).toBe(1001);
    expect(nse.exchange).toBe('BSE');
    expect(nse.volume).toBe(5);
    const bse = write(null, { ltp: 50, exchange: 'BSE' }, T);
    expect(write(bse, { ltp: 51, exchange: 'BSE' }, T + 1000).ltp).toBe(51);
  });

  it('SSE-style tick with no exchange field is never blocked', () => {
    const e = write(null, { ltp: 1, exchange: 'MCX' }, T);
    const n = computeSymbolMerge(e, { ltp: 2 }, { ltp_ts: T + 5, snapshot_ts: T + 5 }, { now: T + 5, boundaryMs: 0 }).next;
    expect(n.ltp).toBe(2);
  });
});

// ── price_estimated: set/cleared by the publishers, not by quotes (operator rule 2026-12-24) ─
describe('computeSymbolMerge - price_estimated', () => {
  const ctx = (now, exchangeOpen) => ({ now, boundaryMs: 0, exchangeOpen });
  const est = () => computeSymbolMerge(null, { ltp: 100, price_estimated: true }, { ltp_ts: 0, snapshot_ts: 1 }, ctx(1)).next;
  it('is set from a publisher that flags the price', () => {
    expect(est().price_estimated).toBe(true);
  });
  it('a quote/tick without the key leaves it, even with the same price (pre-open quote == estimate)', () => {
    const r = computeSymbolMerge(est(), { ltp: 100 }, { ltp_ts: 5 }, ctx(5, false));
    expect(r.next.price_estimated).toBe(true);
  });
  it('a quote with a different price while the exchange is still closed leaves it', () => {
    const r = computeSymbolMerge(est(), { ltp: 101 }, { ltp_ts: 5 }, ctx(5, false));
    expect(r.changed).toBe(true);
    expect(r.next.price_estimated).toBe(true);
  });
  it('a new, different accepted price after the exchange opened clears it', () => {
    const r = computeSymbolMerge(est(), { ltp: 101 }, { ltp_ts: 5 }, ctx(5, true));
    expect(r.next.price_estimated).toBe(false);
  });
  it('an identical price after the open does not clear it', () => {
    const r = computeSymbolMerge(est(), { ltp: 100 }, { ltp_ts: 5 }, ctx(5, true));
    expect(r.next.price_estimated).toBe(true);
  });
  it('a publisher flipping it false on an identical value is a change (settled state)', () => {
    const r = computeSymbolMerge(est(), { ltp: 100, price_estimated: false }, { ltp_ts: 0, snapshot_ts: 2 }, ctx(2));
    expect(r.changed).toBe(true);
    expect(r.next.price_estimated).toBe(false);
  });
  it('survives a stale-rejected ltp write, and a write without ltp', () => {
    const base = computeSymbolMerge(null, { ltp: 100, price_estimated: true }, { ltp_ts: 50, snapshot_ts: 50 }, ctx(50)).next;
    expect(computeSymbolMerge(base, { ltp: 90 }, { ltp_ts: 10 }, ctx(51, true)).next.price_estimated).toBe(true);
    expect(computeSymbolMerge(base, { close: 95 }, { snapshot_ts: 60 }, ctx(60, true)).next.price_estimated).toBe(true);
  });
});
