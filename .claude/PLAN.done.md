# Plan: symbolStore single-arbitrated-value enforcement (Phase 1 — store core)

## Context

Investigation into "Payoff chart LTP frozen while Chg% keeps moving" found the root cause, then a broader operator-requested audit found it's one instance of a systemic pattern: `frontend/src/lib/data/symbolStore.svelte.js` (and several stores built on top of it) let independently-timed write channels — live WebSocket ticks vs. REST polls — feed fields that must move together (`ltp`, `close`, `day_change`, `day_change_pct`), with no reconciliation between channels. A consuming component can read two fields off what looks like "the same snapshot" and get values that were actually written at different times by different sources.

Operator's explicit direction: **the store must not expose multiple values for a similar/related field — it may use multiple internal signals to derive one value, but only one value is ever exposed to consumers.** This plan implements that for the store's core (`symbolStore`). A second, separate pass (not in this plan) migrates the consumers identified by the audit that currently maintain their own bespoke fallback/tiering logic instead of trusting the store.

**Two confirmed defects this phase fixes, beyond the general principle:**

1. **The `ltp` arbitration is a one-way ratchet, not "most recent wins."** Every REST publisher stamps `ltp_ts: 0` specifically so a live WS tick always outranks a REST snapshot's `ltp` (`symbolStore.svelte.js:337`, confirmed intentional — the "BH1 audit-CRITICAL pattern" comment at `marketDataStores.svelte.js:283-284`). This is correct while WS is alive. But once a symbol's WS feed goes silent (e.g. a pruned contract-rollover token alias in `kite_ticker.py`), the stored `ltp_ts` is a real, aging timestamp, and `ltp_ts: 0 < storedTs` is always true — so **no REST poll can ever win again for that symbol, no matter how stale the WS value becomes.** This is the direct mechanism behind the reported bug: LTP froze permanently; `close`/`day_change_pct` (REST-only, no `ltp_ts` gate) kept updating normally.
2. **`close` has no priority ordering between its own writers**, only recency (`snapshot_ts`). Five different publishers (`_publishPositionsRows`, `_publishHoldingsRows`, `publishWatchQuotes`, `publishPulseQuotes`, `_publishMoverRows`) can each write `close` for the same symbol, from different basis sources (`daily_book`-derived prev_close vs. Kite's raw, documented-stale `ohlc.close`), with plain last-write-wins. `publishPulseQuotes`'s `skipCloseSymbols` param is an opt-in mitigation only one caller (`MarketPulse.svelte`) uses — `underlyingSpotStore.svelte.js:179` calls it with none at all.

## Design

All changes are in `frontend/src/lib/data/symbolStore.svelte.js` and `frontend/src/lib/data/symbolStoreArbitration.js`. No consumer files change in this phase.

**1. Fix the `ltp` staleness ratchet.** Add a tunable staleness threshold (start at 45s — matches the existing `_CH_RATE_LIMIT_BACKOFF_SECONDS`-style constant convention elsewhere in this codebase; confirm a sensible value isn't already defined in `tickStaleness.svelte.js` to reuse instead of inventing a second one). Arbitration rule becomes: a REST write's `ltp` is accepted if EITHER the stored `ltp_ts` is `0`/absent (today's rule, unchanged) OR `Date.now() - storedLtpTs > STALE_THRESHOLD_MS` (new — lets REST reclaim the field once WS has gone genuinely quiet, rather than deferring forever). A WS tick always still wins over a REST write when the stored value is fresh, exactly as today.

**2. Fix `close` to a priority-ordered write, not last-write-wins.** Each publisher's write for `close` carries a `source` tag reflecting its known basis quality (highest to lowest): `position`/`holding` (daily_book-derived, the canonical prev_close basis per CLAUDE.md's "close_price / ltp invariant") > `pulse`/`watch` (Kite's raw `ohlc.close`, documented-stale) > `mover` (same raw basis, lowest-frequency). A write is accepted only if its source tag is >= the priority of whatever source currently holds `close` for that symbol, OR the current value is stale past the same threshold from (1). This stops a `pulse`/`watch`/`mover` poll from silently clobbering a `daily_book`-sourced close for a held symbol — making `skipCloseSymbols`-style opt-in mitigations unnecessary (they become the store's own default behavior). Confirm during implementation whether `publishPulseQuotes`'s existing `skipCloseSymbols` param should be removed as redundant, or kept as a belt-and-suspenders no-op — lean toward removing it once the store enforces the same outcome structurally, so there's one mechanism, not two.

**3. Recompute `day_change`/`day_change_pct` inside the store, not from publisher payloads.** Strip reliance on publisher-supplied `day_change`/`day_change_pct` values; whenever the store's write path changes its chosen `ltp` or `close` for a symbol, recompute `day_change_pct = (ltp - close) / close * 100` itself from that same chosen pair (mirroring the existing, already-good pattern in `frontend/src/lib/data/underlyingQuoteUtils.js:buildUnderlyingQuoteUpdate`, which recomputes `day_pct` from whichever `ltp` it just decided to keep — reuse that formula/approach, don't reinvent it). Publisher payloads may still SEND `day_change`/`day_change_pct` (harmless, for back-compat with any caller not yet updated), but the store's read API (`getSnapshot`/`liveSnap`) exposes only its own internally-recomputed value, never a publisher-supplied one.

**4. Preserve, don't touch: `price_source`/`is_animating`.** These are provenance/UI-hint metadata, not competing values for the same conceptual field — keep them as-is (currently they're silently dropped by the `_NUMERIC_FIELDS` allowlist per the audit; worth confirming whether that drop was intentional before deciding whether to also fix it here — if it's a quick, low-risk addition to the allowlist, include it; if it needs its own design discussion, leave it and note it as a follow-up).

**5. Explicit, documented behavior change to flag, not avoid.** CLAUDE.md's "Single arbitrated source per field (Pulse, 2026-10-20)" entry documents that Pulse's left-grid raw `change_pct` column is deliberately live-quote-sourced and NOT tied to the Day P&L% denominator (`_prevCloseSsot` handles that separately and is untouched by this plan). Once `close` is priority-arbitrated inside the store, a HELD symbol's raw Chg% (left-grid column) will, for the first time, consistently use the `daily_book`-basis close instead of occasionally racing with a `pulse`/`watch` poll's Kite-`ohlc.close` basis — a visible, correct improvement, but a change from today's literal behavior. The doc agent must update that CLAUDE.md entry and `docs/specs/PULSE_SPEC.md` §11.3 to describe the new, now-structurally-enforced behavior, so a future reader doesn't assume the old "live-quote-sourced, can race" description is still accurate.

**Out of scope for this phase (name explicitly in the commit/PR, do not attempt):** `underlyingSpotStore.svelte.js` maintains its OWN separate `day_pct`/`prev_close` state (`_quotes` module state) that does not route through `symbolStore` at all today — confirmed a non-trivial, separate consolidation, not a quick win. `resolveAnchorContractSpot`/`pickUnderlyingSpot` fallback chains, `pulseUnified.js:_applyQuoteFields`'s per-field `snap ?? liveQ` patchwork, `portfolioStore.svelte.js`'s remaining third independent `getSnapshot().ltp` sampling (`_liveHoldingsValue`, not yet folded into the 2026-12-01 fix the other two call sites got), and the Payoff chart's `payoffSpot`/`payoffPrevClose` independent tier chains in `derivatives/+page.svelte` — all of these currently implement their OWN bespoke staleness/fallback logic instead of trusting the store; once Phase 1 lands, they should ideally be simplified to just read the store directly, but that migration is Phase 2, a separate plan.

## Agents

- **frontend**: Implement the four numbered changes above in `symbolStore.svelte.js`/`symbolStoreArbitration.js` only. Do not touch any consumer file. Reuse `underlyingQuoteUtils.js:buildUnderlyingQuoteUpdate`'s recompute-on-write pattern rather than inventing new derivation logic. Confirm whether a staleness-threshold constant already exists elsewhere (`tickStaleness.svelte.js`) before defining a new one. Write Vitest coverage per the enforcement tests below.
- **doc**: Update CLAUDE.md's "Single arbitrated source per field (Pulse, 2026-10-20)" entry and `docs/specs/PULSE_SPEC.md` §11.3 to describe the new store-enforced `close` priority ordering and the now-closed `ltp` staleness ratchet, per point 5 above. Add a new CLAUDE.md entry (or extend the existing one) documenting the store's own enforcement as the canonical mechanism going forward, matching the detail level of similar entries in that file.

## Tests

- svelte-check: yes
- vitest: yes — this is the main enforcement gate per the operator's "enforce it" instruction:
  - A property-style test interleaving WS ticks, `publishPositionsRows`/`publishHoldingsRows`/`publishWatchQuotes`/`publishPulseQuotes`/`_publishMoverRows` writes in arbitrary order for one symbol; after every write, assert `day_change_pct` in the exposed snapshot equals `(ltp - close) / close * 100` for whatever `ltp`/`close` pair is currently held — never a value that could only be explained by a stale cross-channel pairing.
  - A test proving a publisher-supplied `day_change`/`day_change_pct` has zero effect on the exposed snapshot (the store always recomputes).
  - A test proving `close` follows the priority rule: a `pulse`/`watch` write never overwrites a `position`/`holding`-sourced close for the same symbol while that close is still fresh.
  - A test proving the `ltp` ratchet fix: seed a WS-sourced `ltp_ts` older than the staleness threshold, then confirm a subsequent REST `ltp` write IS accepted (closing the "frozen forever" bug); confirm a WS tick arriving within the threshold still wins over a REST write as before.
- playwright: yes — add or extend a spec against the live Payoff chart overlay confirming LTP and Chg% never visibly disagree with each other over a short observation window (a lighter-weight regression than reproducing a real dead-feed scenario, which isn't practical in e2e).

## Commit message

```
fix(data): symbolStore enforces one arbitrated value per field — close staleness ratchet closed, close priority-ordered, day_change/pct always store-derived
```

## Done when

- `symbolStore`'s public read API (`getSnapshot`/`liveSnap`) never exposes a `day_change`/`day_change_pct` that wasn't derived from its own currently-held `ltp`/`close` pair.
- A dead WS feed for one symbol no longer permanently locks out a fresher REST `ltp` — confirmed by the new Vitest staleness test.
- A `close` write from a lower-priority source never overwrites a fresher, higher-priority one for the same symbol — confirmed by the new Vitest priority test.
- CLAUDE.md and PULSE_SPEC.md §11.3 updated to describe the new behavior; no stale "can race"/"last-write-wins" description left behind for a surface this plan structurally fixed.
- svelte-check 0 errors, full Vitest suite green, the new/extended Payoff Playwright spec green.
- Explicitly NOT done in this phase (confirmed out of scope above): consumer migration, `underlyingSpotStore` consolidation.
