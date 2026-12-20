# Country-Code Scaffolding for Exchange Selection — Backlog Implementation Plan

**Status:** S0 and S1 DONE and DEPLOYED to prod (2026-12-09, commit `88174f99e`). S2-S9 remain
pending and are separately scheduled, not started. Three real findings surfaced by S1's own
implementation are recorded below (Sprint 1 Outcome, Sprint 4, Sprint 9) — each deliberately left
unfixed this round, flagged for a future sprint. **2026-12-15 addendum (below, after §4): operator
confirmed a near-term US-market expansion plan, which resolves Open Design Question #1 and refines
S9's UI design — still a FUTURE sprint, nothing implemented this round, per explicit operator
instruction ("this is for future, before we implement").**
**Scope:** Introduce an ISO-2 country code (default `"IN"`) at every point where the system selects, groups, validates, or schedules by exchange, so that a future US-market extension has a place to plug in. **Explicitly out of scope:** any actual US exchange, holiday calendar, market-hours data, or US broker adapter. Per CLAUDE.md ("Future multi-market extensibility", 2026-11-25), that remains a separate future decision.
**Basis:** A read-only audit (2026-12-07) of every exchange-selection surface in the codebase. See `project_country_code_exchange_backlog.md` in this session's memory for the raw findings this plan derives from.

---

## 1. Framing: Two Different Bodies of Work

This plan deliberately splits into two tiers because they have different justifications and different risk profiles.

### Tier A — Foundational SSOT consolidation (worth doing regardless of multi-market)

The audit found that the India-only system *already* carries real drift risk with no multi-market involvement at all:

- At least **six** independently-maintained exchange sets, already divergent (`orders_place.py` `_FO_EXCHANGES` includes `BCD`; `actions_preflight.py` `_FO_EXCHANGES` does not; `instruments.py` and `agent_grammar.yaml` omit `BFO`/`NCO`/`BCD` entirely). A preflight check and an order-placement check that disagree on whether `BCD` is an F&O exchange is a latent order-safety bug today.
- The exchange→segment map is hand-copied in **three** places (`agent_engine.py:1266`, `date_time_utils.py:249-253`, `OrderTicket.svelte:1388`), each relying on a comment to stay in sync.
- `frontend/src/lib/marketHours.js:35,40,73` hardcodes minute-of-day open constants that CLAUDE.md says must "stay in lockstep" with `backend_config.yaml` `market_segments` — a hand-sync obligation with no enforcement.

Collapsing these into a single source of truth removes drift risk now, is independently testable, and produces a *single place* to later attach a country key. **Tier A should be done first and could ship on its own even if Tier B is never scheduled.**

### Tier B — Country-code enablement (the operator's stated goal)

Once Tier A exists, adding `country` becomes a change to one registry plus a small set of schema columns, rather than a hunt across 30+ files. Tier B adds the scaffolding: country on the registry, country/timezone on the two calendar-gate tables, country-namespaced segment keys, a country-keyed branch point in the holiday cache, a timezone parameter on the frontend market-hours helpers, and a documented "canonical vocabulary" boundary in the broker adapter layer. All of it defaults to `"IN"` and is behavior-preserving for the live India system.

**Guiding principle for every sprint:** with `country="IN"` everywhere, the system must behave byte-for-byte as it does today. Each sprint's acceptance criteria include a "no behavior change for IN" assertion.

---

## 2. Sprint Overview and Dependency Graph

| Sprint | Tier | Goal | Hard dependency | Independent? |
|---|---|---|---|---|
| S0 | — | Verification spikes (OrderTicket Select liveness; segment-key consumer inventory) | none | Yes |
| S1 | A | Canonical exchange registry (backend SSOT + generated frontend/grammar copies) | none | Yes |
| S2 | A | Consolidate the 3 exchange→segment maps onto the S1 registry | S1 | No |
| S3 | B | Add `country` to the registry; add `country` column to `BrokerAccount` | S1 | No |
| S4 | B | Timezone/country keys on `exchange_schedule` and `market_special_sessions` | S3 | No |
| S5 | B | Namespace `market_segments` keys by country; expose per-segment `timezone` | S2, S3 | No |
| S6 | B | Country-keyed branch point in the holiday 4-tier cache | S3 (S4 preferred) | No |
| S7 | B | Frontend timezone/market-hours parameterization, backed by S5 config | S5 | No |
| S8 | B | Broker adapter "canonical vocabulary" boundary + `_MCX_EXCHANGES` cleanup | S1 | Can run parallel with S3-S7 |
| S9 | B | Order-entry / UI exchange selection: country-filtered options | S0, S3, S7 | No |

S0, S1, and S8 have no upstream dependencies. S2-S7 and S9 form a chain. Nothing in S3-S9 should start until S1 is merged and stable.

---

## 3. Sprint Details

### Sprint 0 — Verification Spikes (read-only, no code) — DONE 2026-12-09

**Goal:** Resolve the two uncertainties that would otherwise change the shape of later sprints.

**Spike 0.1 — Is the OrderTicket Exchange `<Select>` live?**
`frontend/src/lib/order/OrderTicket.svelte` threads `exchange` / `exchangeOptions` / `onExchangeChange` into `frontend/src/lib/order/OrderKnobsRow.svelte`, but the prior audit could not confirm where (or whether) the Select renders in the current template. Determine:
- Whether `OrderKnobsRow.svelte` actually renders a Select bound to those props, or whether they are dead plumbing.
- If dead: S9 becomes "remove or wire" rather than "filter options by country."
- If live: S9 must preserve its current option list exactly for `IN`.

**Spike 0.2 — Inventory of `market_segments` key consumers.**
Before S5 can rename `"equity"` → `"IN.equity"`, every reader of `backend/config/backend_config.yaml:108-125` must be listed: `_segment_is_open()`, `agent_engine.py` `_EXCHANGE_TO_SEGMENT` values, `date_time_utils.py` `_CLOSE_TIME_EXCHANGE_TO_SEGMENT` values, any admin settings UI that displays segment names (`frontend/src/routes/(algo)/admin/settings/+page.svelte` `GATE_EXCHANGES` is a likely consumer), any DB rows that store a segment string, and any log/alert text that embeds the key.

**Acceptance:** Two short findings notes attached to this document. No code.
**Risk:** None.

**Outcome (2026-12-09):**
- **Spike 0.1 — RESOLVED: dead plumbing.** The `OrderTicket.svelte` exchange `<Select>` was deleted in
  commit `271713dde`. Its props threaded into `OrderKnobsRow.svelte` were dead code. Decision: remove
  the plumbing and correct the stale comments; do not wire it. Exchange selection goes through
  `SymbolPanel`'s symbol search. The S9 `OrderTicket` item therefore reduces to "nothing to filter";
  the `SymbolPanel` and admin-settings items remain.
- **Spike 0.2 — consumer inventory carried forward, not re-verified.** The consumer list in this
  section is the 2026-12-07 audit output. No separate findings note was produced in the S0/S1 round.
  S5 must re-run this inventory before it starts.

---

### Sprint 1 — Canonical Exchange Registry (Tier A) — DONE 2026-12-09 (committed `88174f99e`, deployed to prod)

**Goal:** One backend-owned registry defines every exchange the platform knows, with its attributes; every existing hardcoded set becomes a derived view of it.

**New module (proposed):** `backend/shared/exchanges.py` (or wherever the codebase keeps similar shared constants — follow the existing `backend/shared/helpers/` convention). Contents, as a frozen dataclass or equivalent:

```
ExchangeSpec(code, segment, is_fo, is_commodity, country="IN")   # country added in S3
```

Registry rows: `NSE, BSE, NFO, CDS, MCX, BFO, NCO, BCD` (the 8-member superset from `orders_helpers.py:35`).

**Derived views to expose** (replacing the hardcoded sets):
- `ALL_EXCHANGES` → replaces `backend/api/routes/orders_helpers.py:35` `_EXCHANGES` and `backend/api/routes/instruments.py:40` `_EXCHANGES`.
- `FO_EXCHANGES` → replaces `backend/api/routes/orders_place.py:1104` `_FO_EXCHANGES` and `backend/api/algo/actions_preflight.py:123` `_FO_EXCHANGES`.
- `COMMODITY_EXCHANGES` → replaces `backend/brokers/base.py:26` `_MCX_EXCHANGES` (`{MCX, NCO}`).

**Resolving the existing divergences (decisions needed, see §4):**
- `instruments.py` currently exposes only 5 exchanges. Is that an intentional UX restriction (instrument search scope) or stale? If intentional, keep it as a named view (`SEARCHABLE_EXCHANGES`) rather than silently widening it.
- `actions_preflight.py` omits `BCD` while `orders_place.py` includes it. Pick the superset (include `BCD`) unless there is a known reason preflight should reject `BCD`. This is the one place where consolidation *changes* behavior; it must be called out in the PR.

**Frontend and grammar copies:** The frontend cannot import Python. Two options; recommend the first:
1. **Generated artifact.** A small backend script emits `frontend/src/lib/generated/exchanges.json` (and the enum block in `backend/config/grammars/agent_grammar.yaml:1131`) from the registry. A CI/pre-commit check regenerates and fails on diff. This is the same "stay in lockstep" obligation CLAUDE.md already imposes on `marketHours.js`, but enforced.
2. **Runtime fetch.** Expose `/api/meta/exchanges`; frontend loads on boot. Simpler, but makes a static grammar depend on a network call and complicates the command grammar in `frontend/src/lib/command/grammars/agents.js:291`.

Consumers to switch to the generated artifact: `agents.js:291` `_FO_EXCHANGES`, `SymbolPanel.svelte:2462-2476` Exchange filter dropdown, `admin/settings/+page.svelte:309` `GATE_EXCHANGES`.

**Acceptance criteria:**
- Every one of the six backend/frontend/grammar exchange sets is deleted and replaced by a registry import or generated artifact.
- A unit test asserts the registry's `FO_EXCHANGES` equals the union of the two previous `_FO_EXCHANGES` tuples (documents the `BCD` decision).
- A CI check fails if the generated frontend JSON or grammar enum drifts from the registry.
- With `country` absent (not yet added), all existing order-placement, preflight, and instrument-search tests pass unchanged.

**Risk: Medium.** Touches `orders_place.py` and `actions_preflight.py`, both on the live order path. Mitigation: the registry is pure data; the only semantic change is the `BCD` superset decision, which is isolated and testable. Deploy to dev with an explicit "place one `BCD`-less and one normal F&O order" smoke check.

**Patterns to reuse:** Existing frozen-set style in `base.py:26`; existing grammar YAML enum structure; the existing `backend/config/` directory for generated/config artifacts.

**Outcome (2026-12-09):**
- **Implemented:** `backend/shared/exchanges.py` (`ExchangeSpec`, `_REGISTRY`, `ALL_EXCHANGES`,
  `FO_EXCHANGES`, `COMMODITY_EXCHANGES`, `segment_for_exchange`). No `country` field (S3).
- **Generated artifacts:** `scripts/generate_exchange_artifacts.py` emits
  `frontend/src/lib/generated/exchanges.json` and rewrites the 3 exchange enum blocks in
  `backend/config/grammars/agent_grammar.yaml`. Drift is enforced by
  `backend/tests/test_exchange_artifacts_drift.py` as a pytest test, not a separate CI hook.
- **Resolved decisions:**
  - `instruments.py` 5-exchange list was **stale drift**, not an intentional restriction. Widened to
    all 8. The cost is real: roughly 45% more instruments rows per daily fetch (~41k extra for
    BFO+BCD+NCO on top of ~91.6k). No named `SEARCHABLE_EXCHANGES` subset was created.
  - `actions_preflight.py` omitting `BCD` was **drift and a live safety gap**. G1 lot-multiple and
    G2 fat-finger checks were silently skipped for BCD. Superset adopted, so BCD is now covered.
  - Frontend and grammar copies use the **generated-artifact** option (recommendation 1), not a
    runtime fetch.
- **Deliberate deviation from plan:** the drift check is a pytest test rather than a CI or pre-commit
  hook.
- **Real capability change on deploy:** the widened grammar enum lets `BFO`, `BCD` and `NCO` be
  authored in the Console DSL for `place_order`, `order` and `close_position`. The runtime paths
  already handled them.
- **Dead plumbing:** the S0 Spike 0.1 cleanup (`OrderTicket.svelte` / `OrderKnobsRow.svelte`) is
  done. Consumer swaps in `agents.js`, `SymbolPanel.svelte` and `admin/settings/+page.svelte` are
  also done and verified (same commit).
- **Tests:** `backend/tests/test_exchanges_registry.py` (registry shape, FO includes BCD,
  `TestBcdPreflightSafetyGapClosed` at line 190), `backend/tests/test_exchange_artifacts_drift.py`,
  `frontend/src/lib/__tests__/data/exchangeRegistry.test.js`,
  `frontend/e2e/exchange_registry_frontend_switch.spec.js`.
- **Findings surfaced by this sprint's own implementation, not fixed this round:**
  1. **`GATE_EXCHANGES` widening disagrees with the live seeded `exchange_schedule` default rows.**
     The dev `exchange_schedule` default rows are `MCX → [MCX]` and `NON-MCX → [NSE, BSE, NFO,
     BFO, CDS]` (confirmed live) — narrower than the registry-derived widened form default on both
     sides (no `NCO` under MCX, no `BCD` under NON-MCX, since the generated artifact has no
     country/gate concept to split on). This doesn't touch any EXISTING row, only a NEW override an
     operator saves through `admin/settings/+page.svelte` with every checkbox left checked. Needs a
     decision: keep the registry-derived widening (current behavior) or narrow the UI default to
     match the seeded rows exactly. Candidate home: Sprint 5 (namespaces `market_segments` by
     country/segment, the same place `GATE_EXCHANGES` grouping is revisited) or a standalone fix.
  2. **Separate, pre-existing bug — `admin/settings/+page.svelte`'s gate dropdown key `'NSE'` has
     no effect.** `backend/api/helpers/exchange_clock.py` renamed the gate column `NSE → NON-MCX`
     with no alias left behind (confirmed via grep: no code anywhere reads a gate row stored under
     `'NSE'`). A brand-new override saved today under the `'NSE'` key appears to save successfully
     but `_effective_gate_rows("NON-MCX")` never reads it — silently inert. Predates S1, unaffected
     by the registry swap either way. Candidate home: Sprint 4 (calendar-gate tables) — the gate-key
     rename should be threaded into the admin UI at the same time the `timezone`/`country` columns
     are added there.
  3. **Real-money-adjacent defect, predates S1 (commit `271713dde`), confirmed via code reading —
     a dual-listed equity's BSE listing never survives into order submission.**
     `OrderTicket.svelte`'s `exchangeOptions` derivation (~line 639) returns `['NSE','BSE']` for ANY
     equity symbol regardless of actual cache data (an intentional equity carve-out), and
     `_exchangeTouched` can never become `true` — its only possible setter was the Exchange `<Select>`
     that `271713dde` removed from `OrderKnobsRow`'s rendered markup; the prop-threading that used to
     set it was only just now cleaned up as dead code (S0 Spike 0.1 above), but removing dead code
     didn't change this behavior — it was already unreachable before the cleanup too. The `$effect`
     at ~line 1053 therefore always snaps `_exchange` to `exchangeOptions[0]` = `'NSE'`, so picking
     the BSE listing of a dual-listed symbol (e.g. IFCI/RELIANCE) via `SymbolPanel`'s exchange filter
     + search silently resolves to NSE at submission time. Candidate home: Sprint 9 (order-entry/UI
     exchange selection) — needs either a new UI affordance for `_exchangeTouched` or a change to the
     equity carve-out logic; out of scope for a country-code scaffolding sprint on its own.

---

### Sprint 2 — Consolidate the Exchange→Segment Maps (Tier A)

**Goal:** `segment` lives on the S1 registry; the three hand-copied maps become lookups.

**Files touched:**
- `backend/api/algo/agent_engine.py:1266` `_EXCHANGE_TO_SEGMENT` — currently self-described as canonical. Replace with `exchanges.segment_for(code)`.
- `backend/shared/helpers/date_time_utils.py:249-253` `_CLOSE_TIME_EXCHANGE_TO_SEGMENT` — same replacement. Note the asymmetry: this map is used for *close* times; confirm during the sprint that it is genuinely identical to the agent_engine map (the comment claims so) rather than intentionally different for close-time semantics.
- `frontend/src/lib/order/OrderTicket.svelte:1388` `_mktOpenForExchange` — replace the inline if-chain with a lookup into the S1 generated JSON (`segment` field), then dispatch on segment.

**Acceptance criteria:**
- The two backend maps are deleted; a single test asserts `segment_for()` over all 8 codes returns the previously-hardcoded values.
- `_mktOpenForExchange` produces identical output for all 8 codes (frontend unit test against a fixture of the old if-chain results).
- "Mirrors X exactly" comments are removed because there is nothing left to mirror.

**Risk: Medium.** `_segment_is_open()` and the close-time helper gate order placement and algo actions. Mitigation: pure refactor with a golden-table test; no new values introduced.

**Patterns to reuse:** The S1 registry; `_segment_is_open()` as documented in CLAUDE.md remains the gate — only its input lookup changes.

---

### Sprint 3 — Introduce the Country Key (Tier B)

**Goal:** Add `country` to the registry and to `BrokerAccount`. All values `"IN"`. No consumer reads it yet beyond pass-through.

**Files touched:**
- `backend/shared/exchanges.py` — add `country: str = "IN"` to `ExchangeSpec`; expose `exchanges_for_country(cc)` and `country_for_exchange(code)`.
- `backend/api/models.py` `BrokerAccount` — add `country = Column(String(2), nullable=False, server_default="IN")`. **Follow the `VisitorLog.country` precedent exactly**: `String(2)`, ISO-2 uppercase. Add a CHECK or validator for `^[A-Z]{2}$`.
- Alembic migration: add column with server default, backfill not required (default covers it).
- Generated frontend JSON gains a `country` field per exchange.

**Why per-account first (see §4 for the open question):** A broker account is the natural owner of "which country's markets does this credential reach." Kite/Dhan/Groww accounts are all `IN`. A future US broker account would be `US`. Per-exchange country lives on the registry (static data), per-account country on the row (dynamic data); the two must agree, and S9 enforces that at order time.

**Acceptance criteria:**
- Migration applies cleanly on dev and prod snapshots; all existing accounts read `IN`.
- Registry test: every exchange's country is `IN`.
- No route, gate, or adapter behavior changes.

**Risk: Low.** Additive column with default; no reads.

**Patterns to reuse:** `VisitorLog.country` column definition; existing Alembic migration conventions in the repo.

---

### Sprint 4 — Timezone/Country on the Calendar-Gate Tables (Tier B)

**Goal:** Make `exchange_schedule` and `market_special_sessions` safe to hold non-IST rows, without changing how IST rows are read.

**Carry-forward finding (from Sprint 1, 2026-12-09):** `admin/settings/+page.svelte`'s gate
dropdown still keys an override by `'NSE'`, but the gate column itself was renamed `NSE → NON-MCX`
in `backend/api/helpers/exchange_clock.py` with no alias — a new `'NSE'`-keyed override currently
saves but has no effect. Fix the admin UI's key alongside this sprint's own `timezone`/`country`
column additions, since both touch the same form. See Sprint 1's "Findings" item 2 for the full
detail.

**Problem restated:** Both tables store naive SQL `Time` columns that their own docstrings declare as IST (`models.py:2959-2982` `exchange_schedule`, PK `(gate, date, session_name)`; `models.py:2822-2844` `market_special_sessions`, PK `(exchange, date, start_time)`). A row for any other market would be silently read as IST.

**Approach (recommend Option A):**
- **Option A — add a `timezone` column** (IANA string, `server_default="Asia/Kolkata"`) and a `country` column (`String(2)`, `server_default="IN"`) to both tables. Readers (`_segment_is_open()` and whatever builds the gate from `exchange_schedule`) localize using the row's `timezone` instead of a module-level `_IST`. PKs unchanged.
- **Option B — convert to `DateTime(timezone=True)`.** Cleaner long-term but a destructive migration on live gating data and a larger blast radius. Not recommended for the scaffolding phase.

**Files touched:**
- `backend/api/models.py` (both table definitions; update docstrings to say "interpreted in row's `timezone`").
- Alembic migration (additive).
- The reader side of `_segment_is_open()` and the special-sessions reader in `backend/shared/helpers/date_time_utils.py` (which already imports `ZoneInfo` per the audit).
- Any admin UI that writes to these tables (likely `admin/settings/+page.svelte`): must send `timezone`/`country` or rely on the server default.

**Acceptance criteria:**
- Existing rows read with `timezone="Asia/Kolkata"` produce identical open/close decisions (golden test over a sample of real holiday/special-session rows).
- Inserting a row with `timezone="America/New_York"` is accepted and localized correctly in a unit test — proving the hook works — but **no such row is seeded**.
- Docstrings no longer say "IST"; they say "local to `timezone`."

**Risk: High.** These tables *are* the market-hours gate. A bug here either blocks all orders (fail-closed) or allows orders during a holiday (fail-open). Mitigation: feature-flag the new reader path behind a config toggle for one release; compare old-vs-new decisions in shadow mode and log divergences before cutting over. Do not combine with S5 in one deploy.

**Patterns to reuse:** The existing `exchange_schedule` / `market_special_sessions` abstractions and `_segment_is_open()` exactly as CLAUDE.md prescribes — this sprint parameterizes them rather than adding a parallel check.

---

### Sprint 5 — Namespace `market_segments` by Country and Expose Timezone (Tier B)

**Goal:** Segment keys in `backend/config/backend_config.yaml:108-125` become collision-proof, and each segment declares its timezone.

**Change:**
```yaml
market_segments:
  IN.equity:     { timezone: Asia/Kolkata, sessions: [...] }
  IN.commodity:  { timezone: Asia/Kolkata, sessions: [...] }
```

**Files touched:**
- `backend/config/backend_config.yaml:108-125`.
- Every consumer identified in Spike 0.2. The S2 registry's `segment` values change from `"equity"` to `"IN.equity"` (or the registry composes `f"{country}.{segment}"` — see §4).
- `_segment_is_open()` and the close-time helper in `date_time_utils.py` — read `timezone` from the segment config instead of module-level `_IST`.
- `admin/settings/+page.svelte:309` `GATE_EXCHANGES` — grouped by `country` then `segment`.

**Compatibility shim:** For one release, accept both bare and namespaced keys in the loader (bare → prefix `IN.`), log a deprecation warning on bare keys, then remove the shim.

**Acceptance criteria:**
- All gate decisions identical for IN (golden test).
- Loader rejects a segment with no `timezone`.
- No DB row, log line, or UI label still shows a bare `"equity"`/`"commodity"` (Spike 0.2 inventory fully addressed).

**Risk: High** (same reason as S4 — gating). Mitigation: shim period; separate deploy from S4.

**Patterns to reuse:** Existing YAML config loader; `_segment_is_open()`.

---

### Sprint 6 — Country-Keyed Branch Point in the Holiday Cache (Tier B)

**Goal:** Make `fetch_holidays` (`backend/brokers/broker_apis.py:3628`) country-aware in *structure*, without adding any non-IN source.

**Current state:** 4-tier cache (in-process LRU → module TTL → PostgreSQL → cold-boot `nseindia.com/api/holiday-master`), keyed on `timestamp_indian().date()`.

**Change:**
- Signature becomes `fetch_holidays(country: str = "IN", ...)`.
- Cache keys at tiers 1-3 gain the `country` component (`(country, date)`); the `market_holidays` table gains a `country` column (`String(2)`, default `IN`) alongside its existing `exchange` column.
- Tier 4 becomes a dispatch: `_TIER4_SOURCES = {"IN": _fetch_nse_holiday_master}`. Any other country raises `NotImplementedError("no holiday source registered for country X")` — fail loud, never fail open.
- The "today" date for cache keying uses the country's timezone (from S5 config) instead of `timestamp_indian()`.

**Acceptance criteria:**
- `fetch_holidays()` with no args returns exactly what it returns today (golden test against the PG tier).
- `fetch_holidays("US")` raises `NotImplementedError` at tier 4 and does *not* poison tiers 1-3.
- The 4-tier structure is unchanged — only keys and the tier-4 dispatch table are added.

**Risk: Medium.** Holiday data gates trading days. Mitigation: cache-key change can cause a one-time cold miss on deploy; schedule outside market hours.

**Patterns to reuse:** The existing 4-tier cache structure verbatim; the existing `market_holidays` table.

---

### Sprint 7 — Frontend Timezone/Market-Hours Parameterization (Tier B)

**Goal:** Remove hardcoded `Asia/Kolkata` and minute-of-day constants from `frontend/src/lib/marketHours.js` by sourcing them from backend config.

**Files touched:**
- `frontend/src/lib/marketHours.js:35,40,73` — `MCX_OPEN_MIN`, `NSE_OPEN_MIN`, `timeZone: 'Asia/Kolkata'` replaced by values read from a generated `frontend/src/lib/generated/marketSegments.json` (emitted from S5's `market_segments` by the same generator as S1). Functions gain a `segmentKey` or `country` parameter defaulting to `"IN"`.
- `frontend/src/lib/dateFormat.js`, `frontend/src/lib/stores.js`, and the component-level `IST` references found in the audit — introduce a single `frontend/src/lib/tz.js` exporting `tzFor(country)`; replace literal `'Asia/Kolkata'` with `tzFor('IN')`. This is mechanical and can be done file-by-file.

**Acceptance criteria:**
- The CLAUDE.md "stay in lockstep" obligation for `marketHours.js` is replaced by the generator + CI diff check (the same mechanism as S1).
- Snapshot tests of market-open/close rendering unchanged for IN.
- `grep -r "Asia/Kolkata" frontend/src` returns only `tz.js`.

**Risk: Low-Medium.** Display and client-side gating only; the backend gate is authoritative. Still, a wrong client-side "market closed" banner is a UX regression — use existing Playwright coverage.

**Patterns to reuse:** The S1 generated-artifact mechanism; existing `marketHours.js` function signatures (add params with defaults rather than rename).

---

### Sprint 8 — Broker Adapter Canonical-Vocabulary Boundary (Tier B, parallelizable)

**Goal:** Make explicit — in code and docstrings — that the platform's canonical exchange vocabulary is the S1 registry, *not* "Kite's exchange code," and give the adapter layer a country check.

**Files touched:**
- `backend/brokers/adapters/dhan.py:755` `_dhan_exchange(kite_exchange)` and `:2399` `_dhan_exchange_to_segment`; `backend/brokers/adapters/groww.py:404` `_groww_exchange_and_segment(kite_exchange)` — rename parameter `kite_exchange` → `exchange` (canonical registry code); docstring states the mapping is from platform-canonical to broker-native. No value changes.
- `backend/brokers/base.py:48` `_validate_exchange_qty_multiple` — currently uses the Kite instruments-cache lot-size table. Add a guard: if `country_for_exchange(exchange) != "IN"`, raise rather than silently consult an India-only table. Document that the lot-size source is per-country.
- `backend/brokers/base.py:26` `_MCX_EXCHANGES` — already replaced in S1 by `COMMODITY_EXCHANGES`; confirm.
- Add `supported_countries: frozenset[str]` as a class attribute on the base adapter (`{"IN"}` for Kite, Dhan, Groww). A single base-class check rejects an order whose exchange country is not in the adapter's set.

**Acceptance criteria:**
- No adapter function names or parameters say "kite" when they mean "canonical."
- Base-adapter test: order on an exchange with country ≠ adapter's `supported_countries` is rejected before reaching the broker.
- All existing adapter tests pass.

**Risk: Low-Medium.** Renames on the order path; purely mechanical. The new country guard is a fail-closed addition that cannot fire for IN.

**Patterns to reuse:** Existing base-adapter validation hooks (`_validate_exchange_qty_multiple` is the model).

---

### Sprint 9 — Order-Entry / UI Exchange Selection (Tier B)

**Goal:** Wherever the UI lets a user choose an exchange, the option list is derived from `exchanges_for_country(account.country)`.

**Carry-forward finding (from Sprint 1, 2026-12-09):** a dual-listed equity's BSE listing never
survives into order submission — `OrderTicket.svelte`'s `exchangeOptions` always returns
`['NSE','BSE']` for an equity symbol, and `_exchangeTouched` can never become `true` since its only
setter (the Exchange `<Select>`) was removed in `271713dde`, so the ticket always snaps to NSE
regardless of which listing was picked via `SymbolPanel`'s filter. This sprint's own UI-affordance
work is the natural place to fix it (either restore a touched-state setter or change the equity
carve-out). See Sprint 1's "Findings" item 3 for the full detail.

**Files touched (shape depends on Spike 0.1):**
- `frontend/src/lib/order/OrderTicket.svelte` / `OrderKnobsRow.svelte` — if the Select is live, `exchangeOptions` becomes `exchangesForCountry(selectedAccount.country)` from the generated JSON. If dead, remove the plumbing or wire it (operator decision).
- `frontend/src/lib/SymbolPanel.svelte:2462-2476` Exchange filter — same derivation.
- `frontend/src/routes/(algo)/admin/settings/+page.svelte:309` `GATE_EXCHANGES` — grouped by `country` then `segment`.
- Backend: `orders_place.py` and `actions_preflight.py` add a check that `country_for_exchange(order.exchange) == account.country`; mismatch → reject with a clear error. For IN this can never fire.

**Acceptance criteria:**
- With a single IN account, every dropdown shows exactly the options it shows today.
- Backend rejects an exchange/account country mismatch (unit test with a synthetic `country="XX"` account).

**Risk: Medium.** Order-entry UI plus a new server-side rejection. Mitigation: the rejection is unreachable for current data; UI changes are option-list derivation only.

---

## 4. Open Design Questions (operator decisions required before S3)

1. **Where does `country` live as the primary key: per-account, per-exchange, or per-segment?**
   This plan proposes all three with a strict ownership: *registry* (per-exchange, static) is authoritative for "which country is NSE in"; *`BrokerAccount.country`* (per-account) is authoritative for "which country can this credential trade"; *segment keys* (per-segment, config) carry the timezone. S9 enforces agreement at order time. Alternative: country only on the registry, derived everywhere else — simpler, but gives no place to express "this broker account is US-capable" when that day comes.
   **Resolved 2026-12-15:** operator confirmed both per-exchange (registry) and per-account
   (`BrokerAccount.country`) are wanted, matching this plan's original proposal exactly — not the
   simpler alternative. See §4a for the refined UI design this unlocks and the sequencing decision
   (ship both fields in the same sprint that onboards the first non-`IN` account, not ahead of it).

2. **Namespaced segment keys (`IN.equity`) vs. a parallel `country` field on each segment?**
   Namespacing (S5) is collision-proof by construction and greppable. A parallel field keeps keys short but reintroduces the risk that two countries both define `"equity"` and a lookup silently picks one. Recommendation: namespace.

3. **Should the registry compose segment as `f"{country}.{segment}"` or store the full namespaced key?**
   Composition keeps `segment` a short enum; storing the full key makes the registry the literal SSOT. Minor; pick one before S2 lands so S2 doesn't need to be redone in S5.

4. **Consolidate the three exchange→segment maps first (S2) as a standalone cleanup, or fold into S3's country addition?**
   Recommendation: standalone (S2 then S3). Each is a separately reviewable, separately revertable PR on a safety-critical path. Folding saves one PR and costs a larger blast radius.

5. **`instruments.py` 5-exchange list — intentional search restriction or stale?** Decides whether S1 widens it or names it as a deliberate subset.
   **Resolved 2026-12-09:** stale drift. Widened to all 8 (see S1 outcome).

6. **`actions_preflight.py` omitting `BCD` — intentional or drift?** S1 proposes the superset; if there is a reason preflight should reject `BCD`, it needs to be an explicit rule, not an omission.
   **Resolved 2026-12-09:** drift and a live safety gap. Superset adopted (see S1 outcome).

7. **Generated artifact vs. runtime fetch for frontend copies of the registry (S1) and segment config (S7)?** Recommendation: generated artifact with CI diff check, because the command grammar (`agents.js`) must be available synchronously.
   **Resolved 2026-12-09 for S1:** generated artifact chosen. The diff check runs as a pytest test.
   S7's segment config remains open until S7 starts.

8. **`exchange_schedule` / `market_special_sessions`: add `timezone` column (Option A) or convert to tz-aware `DateTime` (Option B)?** Recommendation: Option A for scaffolding; Option B is a candidate for the real US-enablement project.

9. **Shim duration for bare segment keys in S5** — one release, or until a specific date?

10. **S0 outcome for the OrderTicket Select** — remove dead plumbing, or wire it? Only decidable after the spike.
    **Resolved 2026-12-09:** dead, removed (see S0 outcome).

---

## 4a. 2026-12-15 Addendum — Operator-Confirmed US-Market Timeline; Refined Design for S9

**Context.** During an unrelated bug-investigation session, the operator confirmed a near-term plan
to add a US market ("we are going to adapt it for us market soon"), and asked for a full
implementation plan for showing country/exchange identity across order entry, Positions, Holdings,
and Pulse. A six-perspective planning council (architect, UX, risk, performance, devil's advocate,
external research) was run against the literal ask — "a visible country badge on every symbol
everywhere." The council returned 0 APPROVE / 4 CONCERN / 2 BLOCK against that literal design, for
reasons that refine this backlog's existing S9 rather than replace it. This addendum records the
refined design; **nothing in it has been implemented — it is scope and design guidance for S9 and S3
when they are actually scheduled.**

**What the council found, condensed:**
- **No reference platform shows a persistent per-row country or exchange badge.** TradingView,
  Bloomberg, Interactive Brokers, and Zerodha itself all surface exchange identity only at
  *decision points* (symbol search/picker, order confirmation) — never painted into every grid row.
  Zerodha's own support docs state a holding "is not mapped to a specific exchange," so even an
  exchange-level badge on the Holdings grid would be semantically wrong; a country badge there would
  be strictly worse. Full citations in the council transcript (session `exchange-symbol-nav-payoff-
  audit`, 2026-12-14/15).
- **Country is not always reliably derivable from exchange.** India's own GIFT City exchange (India
  INX) is country `IN` but trades in USD on different hours than the rest of the domestic market —
  a reminder that a future `country_for_exchange()` lookup must stay an explicit per-exchange
  registry field (as S3 already proposes), never a pattern-matched guess (e.g. "any NSE-family code
  is India"), the same principle this codebase already applies to not guessing exchange from a bare
  symbol string (next bullet).
- **A bare tradingsymbol string does NOT uniquely determine exchange today, and this has already
  caused a real incident.** Confirmed 2026-12-11: a tradingsymbol can collide across MCX and NCO
  (two different real contracts sharing one string), and dual-listed equities (RELIANCE, IFCI, etc.)
  trade identically-named on both NSE and BSE. A "best-effort cache guess" at exchange from a bare
  symbol silently outranked a position's own broker-confirmed exchange and nearly routed a close
  order to the wrong exchange before the fix. This is the concrete, already-proven case for "every
  symbol must be tied to exchange" — not a hypothetical future need. See
  `OrderTicket.svelte:_resolvedExchange`'s 2026-12-11 fix comment for the full incident.
- **The real, currently-live motivating use case for country is narrower than "show it everywhere":
  it's a *filter*, not a *label*.** The operator's own stated need — SymbolPanel's
  `.oes-exch-filter` dropdown (`frontend/src/lib/SymbolPanel.svelte:2511-2521`) already lists all 8
  exchanges flat, and will grow past a dozen once US exchanges are added — is best served by a
  country pre-filter that narrows the exchange list, and a parallel country *selector* on Positions/
  Holdings/Pulse that narrows which accounts'/exchanges' rows are shown. Both are the same UI
  pattern this app already ships successfully (the account selector; the 2026-12-09 currency
  selector) — not a new display paradigm, and not a new per-row grid column.

**Refined S9 design (supersedes S9's "Files touched" list above in shape, not in sprint number):**
1. **No schema change needed on `PositionRow`/`HoldingRow`/Pulse row payloads.** Both already carry
   `account` and `exchange`. Once S3 ships `country_for_exchange()` (registry) and
   `BrokerAccount.country` (one column), the frontend can derive "this row's country" entirely
   client-side from its own `account` + `exchange` fields against two small, already-cached lookups
   — no new field needs to be injected into any API response. This avoids the architect's core
   objection (country as a second, duplicated source of truth riding on every row).
2. **Order entry:** the country selection narrows `.oes-exch-filter`'s option list via
   `exchanges_for_country()` — exactly S9's existing acceptance criterion ("with a single IN
   account, every dropdown shows exactly the options it shows today").
3. **Positions/Holdings/Pulse:** a country selector (same component pattern as the account
   selector), when more than one country's accounts exist, filters the grid to that country's rows.
   With only `IN` accounts, the selector has one option and is effectively invisible/no-op — do not
   build this specific control's UI until the first non-`IN` account is actually being onboarded,
   per the sequencing note below.
4. **No visible per-row country or exchange badge is added anywhere** (MarketPulse Positions/
   Holdings grids, the derivatives Legs grid, NavStrip) — confirmed by both the council and external
   research as the wrong pattern; these surfaces keep showing `row.exchange` only as an internal
   field (already read today for the row-actions menu, per `MarketPulse.svelte:symRenderer`), not as
   visible text.

**Sequencing refinement (narrows, not changes, §5 below):** S3's two schema fields
(`ExchangeSpec.country`, `BrokerAccount.country`) are cheap, additive, and *could* ship any time
S1 is stable — but there is no reason to, since nothing reads them until S9. Recommend bundling S3's
schema work into the SAME sprint that actually onboards the first non-`IN` broker account, rather
than shipping inert columns years ahead of their first reader. S9's filter-selector UI work follows
immediately after, in the same sprint.

**Does not change:** Tier A's independent value (S2's segment-map consolidation remains worth doing
regardless of multi-market timing); S4-S8's scope or sequencing; any acceptance criterion already
written above.

---

## 4b. 2026-12-15 Surface Inventory — Concrete Attachment Points for S9's Country Selector

A whole-frontend audit (read-only, nothing implemented) located every existing account/exchange
selector and every grid that would need country awareness, so S9 starts from a concrete list rather
than a re-derivation. Paths are relative to `frontend/src/`.

**Four findings that change S9's shape, not just its file list:**
1. **The navbar currency control is NOT reusable as the country selector.** `currencyStore` was
   already renamed from `country` to `region` internally (`lib/data/currencyStore.svelte.js:13-18`)
   specifically to avoid colliding with the future `BrokerAccount.country` — confirming the two
   features were already recognized as distinct. A country selector needs its own store; it must not
   merge into this control's state. (Minor leftover, fix whenever this area is next touched: the
   localStorage key is still named `rbq.cache.currency-country.v1`, `:73`.)
2. **Account option lists come from three different places today** — `lib/data/accounts.js`
   (`getAccountsSync`/`loadAccounts`), the `connStatus.accounts` store, and per-page `availableAccounts`
   derived from each page's own rows. The cleanest single attachment point for a country pre-filter is
   the first two, plus a client-side `BrokerAccount.country` lookup — not each page's derived list.
2a. **Two hardcoded exchange lists already bypass the S1 registry** — `lib/order/OrderTicket.svelte:664-668`
   (`_kindExchangeFallback`, already missing BCD/NCO) and `lib/SymbolPanel.svelte:355` (hardcoded
   `['NSE','BSE']`). These are pre-existing SSOT drift, independent of country — worth fixing as part
   of whichever sprint touches this area next, since a country-aware exchange list can't be built on
   top of a list that's already wrong.
3. **OrderTicket's own account picker is not what order entry actually shows** — OrderTicket is
   mounted only by SymbolPanel with `accountHidden={true}` (`SymbolPanel.svelte:2717`); the real
   picker is `SymbolPanel.svelte:2501`.

**Account selectors found (10) — attach a country selector as a sibling control at each, narrowing
that control's own option list:**
- `SymbolPanel.svelte:2499-2510` (order-entry account picker) — **primary target**; also narrows the
  exchange filter below via the same selection.
- `SymbolPanel.svelte:2943-2957` (per-basket-leg account picker) — inherits the primary selector,
  no control of its own needed.
- `OrderTicket.svelte:2947-2960` — hidden today (`accountHidden`); not applicable unless OrderTicket
  is ever mounted standalone.
- `MarketPulse.svelte:5172-5179` (Positions card header) — gated by `accountPicker` (only true on
  `routes/(algo)/pulse/+page.svelte`); add as a sibling in the same `.mp-head-acct` slot.
- `MarketPulse.svelte:5219-5226` (Holdings card header) — same gate and slot as the Positions
  header above; add the same sibling control.
- `PerformancePage.svelte:2301-2315` — scopes Funds/NAV/Summaries/Detail grids; add as a sibling in
  the same `.perf-ts-row`.
- `routes/(algo)/admin/derivatives/+page.svelte:6033-6040` (`opt-acct`) — also narrows the
  `opt-und` underlying picker at `:6044` (mixed NSE/MCX roots today).
- `LogPanel.svelte:2163-2167` (`ActivityAccountSelect`) — low priority (log/order surfaces).
- `routes/(algo)/admin/history/+page.svelte:859`/`:889` (Tradebook/Ledger) — add as siblings. The
  free-text account inputs at `:587`/`:592` have no dropdown to attach to; leave as free text or
  convert to a picker first.
- `routes/(algo)/admin/brokers/+page.svelte:909-918` (connection-events filter) — optional, low value.

**Exchange selectors/filters found (5):**
- `SymbolPanel.svelte:2511-2521` (`.oes-exch-filter`) — **primary target**, already known. Options
  are `'ALL'` + `exchangeRegistry.all_exchanges`; the country selection narrows this via
  `exchanges_for_country()`.
- `ChartWorkspace.svelte:1826-1849` — `SymbolSearchInput` with no `exchangeFilter` passed today; add
  a country pre-filter once search can return mixed-country results.
- `AddToPulseModal.svelte:310-325` — watchlists are not account-scoped, so this needs an
  exchange-based (not account-based) country pre-filter.
- `admin/settings/+page.svelte` `GATE_EXCHANGES` (`:344-348`, `:1001-1004`, `:1029`) — not a filter;
  becomes namespaced by country under S5, handled there, not here.
- `SymbolSearchInput.svelte:34`/`:123-128` — the shared `exchangeFilter` prop, currently a single
  value or `'ALL'`. Every country filter above routes through here, so it will likely need to accept
  a set of exchanges (one country's worth) instead of one value.

**Grids (Positions/Holdings/Pulse/Legs/Performance):** all already covered by the account-selector
attachment points above — a grid's row scope follows whichever account/country selector controls it,
with no separate per-grid control needed. Two standalone gaps found: `dashboard/+page.svelte`'s
`NavBreakdown accountFilter` state (`:252`, `:294`, `:1424`) has no picker UI at all today (the import
is unused, the picker was previously removed) — would need a selector built from scratch, not a
sibling addition. `orders/+page.svelte`'s `_actAccountFilter` is similarly wired with no picker.
Both low priority.

**Broker account administration — where `BrokerAccount.country` gets its form input:**
`admin/brokers/+page.svelte:781-798` (Create/Edit form) — add Country as a sibling field next to the
`bf-broker` `<Select>` (`:796`), with country chosen first so `BROKER_OPTIONS` (`:157-164`, currently
all-Indian) can itself become country-scoped. The accounts list table (`:651-663`) is an admin table,
not a trading grid the no-badge rule applies to, so a Country column there is a separate, defensible
operator decision.

**CLI/agent grammar:** no natural country token needed — `account=` already implies country once
`BrokerAccount.country` exists, and `exchange=`/`listExchangesForSymbol` already resolve the rest.
Excluded.

**Explicitly excluded (cross-account aggregates with no single country, or no real control surface):**
NavStrip / `PositionStrip.svelte` and its `NavBreakdown` popup, `NavCard.svelte`, the public
performance page, the investor portal, Simulator/Replay panels (dev-only), `BrokerHealthBadge.svelte`
(must always show every account), and forensic free-text admin inputs (MCP mint form, audit page).

---

## 4c. 2026-12-15 — Country-Currency Design (operator proposal, validated with one correction)

**Operator's rule:** every country has an associated currency. A symbol's own values display in its
symbol's native currency, derived from its country — no currency label needed on an individual row
(mirrors the already-decided "no per-row country badge" rule in §4a). Wherever values are
**aggregated** (summed across rows that may span more than one country/currency), the result must
show which currency it's in.

**Correction before this can be implemented: currency must be a field on the EXCHANGE registry, not
derived from country.** Country→currency is not reliably 1:1 in this platform's own domain — India's
GIFT City exchange (India INX) is country `IN` but trades in USD, not INR. The same principle §4a
already established for country (never pattern-matched or assumed, always an explicit per-exchange
registry field) applies identically to currency. Concretely: `ExchangeSpec` gains both `country: str`
(S3, already planned) and `currency: str` (new, same sprint) — not `currency` computed from `country`.

**How this reconciles with the existing 2026-12-09 currency selector, rather than conflicting with
it:** that feature is today a blanket "convert every money value to the chosen display currency"
toggle, applied uniformly regardless of what currency a position is actually denominated in. The
operator's rule narrows its correct future scope:
- **Individual rows** (a position, a holding, a single Pulse row): render in that row's OWN native
  currency (from its exchange's `currency` field), never converted, never labeled — exactly like the
  no-badge rule for country.
  country "noise" for a single-currency book, now applies symmetrically to currency.
- **Aggregates** (NavStrip pills, PerformancePage totals, any TOTAL row that could legitimately sum
  legs across more than one currency once a second country's accounts exist): convert every leg to
  one common display currency first — reusing the EXISTING 2026-12-09 FX-rate conversion machinery
  verbatim, no new conversion logic needed — and then the rendered aggregate shows its own currency
  code explicitly (e.g. an amount plus "USD"/"INR"), which the existing feature does not currently
  enforce (it shows a symbol based on the global toggle, with no explicit code on the number itself).
- **Today, with every exchange `IN`→`INR`, this is a complete no-op**: every row and every aggregate
  already renders in INR, so no visible change happens until a non-INR exchange's positions exist.

**Resolved 2026-12-15 (operator: "agree"):** `nav_cash`/`nav_positions`/`cash_total` and every other
persisted NAV/P&L figure stay INR-denominated internally, exactly as today. Currency conversion
(whichever display currency is chosen) applies only at render time, never to stored values or to the
NAV math itself — the existing Kite real-cash NAV formula and its invariants (CLAUDE.md's "Kite
real-cash NAV fix" entry) are untouched by this feature regardless of how many currencies exist later.

---

## 5. Sequencing Recommendation

- **Immediately schedulable, zero dependencies:** S0, S1, S8.
- **After S1 is stable in prod for at least one full trading week:** S2, then S3.
- **S4 and S5 must be separate deploys**, each outside market hours, each behind a shadow-compare toggle for the gate decision. Do not stack them.
- **S6, S7, S9** after S5.
- Run `/tlm` (full) after S1, S2, S4, S5.
- Run `/6d-audit` with emphasis on D5 (Broker Compliance) after S8 and S9.

---

## 6. What This Plan Deliberately Does Not Do

- Does not add any US exchange, holiday source, session times, or lot-size table.
- Does not add a US broker adapter or change the Kite/Dhan/Groww wire protocols.
- Does not convert existing naive `Time` columns to tz-aware `DateTime`.
- Does not change any gating decision for `country="IN"` — every sprint carries a golden-table or shadow-compare test asserting this.
- Does not retrofit the ~30 files that reference IST beyond replacing the literal with a `tzFor("IN")` / segment-timezone lookup; per CLAUDE.md, broader retrofitting remains out of scope.

---

### Critical Files for Implementation

- `backend/shared/exchanges.py` (new — the canonical registry every sprint hangs off; S1/S3)
- `backend/api/models.py` (`BrokerAccount.country`, `exchange_schedule`, `market_special_sessions`; S3/S4)
- `backend/config/backend_config.yaml` (`market_segments` namespacing + timezone; S5)
- `backend/shared/helpers/date_time_utils.py` (`_CLOSE_TIME_EXCHANGE_TO_SEGMENT`, `_segment_is_open()` reader, IST localization; S2/S4/S5)
- `backend/brokers/broker_apis.py` (`fetch_holidays` 4-tier cache, country-keyed tier-4 dispatch; S6)
