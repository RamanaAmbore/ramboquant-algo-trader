# Plan: Priority P&L sync fix + Country-code backlog Sprint 0/1

## Context

Two independent work items, sequenced priority-first per the operator's own framing.

**Priority item:** the operator flagged the daily 05:30 IST Kite Console Playwright
screen-scraper (`scripts/kite_console_pnl_sync.py`) as broken for P&L/trades/ledger.
Investigation confirmed it live on prod: the MTD marker
(`task_markers.kite_console_pnl_sync_last_mtd_end_date`) has **never been written once**
since the feature shipped on 2026-12-03 — every single daily run since has failed on at
least one account/segment's tradebook scrape, so `ok_tradebook_ledger` has never been
True for both accounts on the same day. Separately, the commodities `pnl` report type for
both accounts is stuck 5-6 days behind (last `pull_range_end` 2026-12-03/04), because the
2026-12-04 CSV-regeneration staggered-wait fix was deliberately scoped to
"tradebook/ledger only" and never extended to `pnl`. Two confirmed, distinct root causes,
both in the same file, neither a recurrence of an already-fixed incident. Dhan's sync is
confirmed healthy (genuinely no new trades, not a defect) — out of scope.

**Country-code backlog:** the operator asked to begin implementing
`docs/audits/BACKLOG_COUNTRY_CODE_EXCHANGE.md` (a 10-sprint plan from a 2026-12-07 audit,
scaffolding an ISO-2 country code at every exchange-selection point for a future
multi-market extension). That document's own sequencing rule is explicit:
"Immediately schedulable, zero dependencies: S0, S1, S8... After S1 is stable in prod for
at least one full trading week: S2, then S3." S4/S5 are flagged HIGH risk (they touch the
live market-hours gate) and must each be a separate, shadow-compared deploy outside market
hours — they are explicitly not for this round. This plan therefore implements S0 (now
resolved) and S1 (the canonical exchange registry) only, and defers S2-S9 to future,
separately-scheduled rounds, exactly as the backlog document itself prescribes.

Three of S0/S1's open decisions were investigated fresh (read-only) this session, closing
every blocker S1 needs:
- **Spike 0.1 (OrderTicket Exchange Select):** confirmed DEAD. The actual Select was
  deleted in commit `271713dde` ("remove exchange knob..."), but the `exchange`/
  `exchangeOptions`/`onExchangeChange` props were left threaded into
  `OrderKnobsRow.svelte` and several stale comments in `OrderTicket.svelte` still describe
  a control that no longer exists. Exchange selection in practice now happens one level up,
  through `SymbolPanel`'s own symbol search (`exchangeFilter`/`onPick`). Per the backlog's
  own rule ("If dead: S9 becomes 'remove or wire'"), this plan removes the dead props/
  callback and corrects the stale comments — a small, low-risk cleanup, not a new feature.
  This is a Sprint 9 concern per the backlog's numbering, but it's small enough to fold into
  this round as cleanup since the spike already fully resolved it.
- **Decision #5 (`instruments.py`'s 5-exchange list):** confirmed STALE DRIFT, not an
  intentional restriction (no comment/docstring/test anywhere marks it deliberate; the
  function's own docstring says "across all relevant exchanges," language implying
  comprehensiveness; the list was never touched when `BFO`/`NCO`/`BCD` were added elsewhere).
  S1 widens it to the full registry.
- **Decision #6 (`actions_preflight.py` omitting `BCD`):** confirmed STALE DRIFT — a real,
  live safety gap. `_preflight_validate_lots()`'s own docstring says G1/G2 "applies
  uniformly to every F&O exchange," but its local `_FO_EXCHANGES` tuple omits `BCD`, so a
  BCD order currently skips the lot-multiple and fat-finger-cap safety checks every other
  F&O exchange gets. S1 fixes this as part of the registry consolidation.

## Part 1 — Priority fix: Kite Console P&L sync reliability

**File:** `scripts/kite_console_pnl_sync.py`

1. **Root cause A — `navigate_to_reports()`'s retry/timeout mitigation is now
   insufficient.** Its existing two-tier timeout (20s then 45s, 3 retries) was built for an
   occasional expiry-day glitch; since the 2026-12-03 "daily MTD" change made tradebook
   scraping run every weekday, the same long-lived browser page/context getting reused
   across an account's whole run accumulates enough resource pressure that tradebook scrapes
   now fail chronically (confirmed in prod logs on 7 of the last 7 days). Fix: give each
   segment/report-type its own fresh page/context within an account's run, instead of
   reusing one `page` object for the whole run. Add a telemetry log line distinguishing
   "navigation timeout" from a genuine Kite-side `5xx` (confirmed one instance, ZJ ledger
   2026-12-08, was a real upstream `503` — that case should fail fast and loud, not retry
   into the same resource-pressure trap).
2. **Root cause B — the `pnl` report type never got the 2026-12-04 staggered-wait fix.**
   `KiteConsoleReportsPage.trigger_download()`'s `_CSV_EXPORT_STALENESS_WAIT_BASE_S`/`_CAP_S`
   escalating wait (between confirmed-fresh render and the download click) was scoped to
   "tradebook/ledger only" per that fix's own commit. Extend it to `pnl` too — same
   mechanism, same constants, just widen the `report_type` check that gates it.
3. Both fixes degrade one chunk only on failure (existing convention in this file — never
   abort the rest of an account's run), per the file's own established invariants.

**Test requirement:** extend `backend/tests/test_kite_console_pnl_sync.py` — a test proving
`trigger_download()`'s staggered wait now applies to `pnl` requests identically to
tradebook/ledger, and a test for the fresh-page-per-segment behavior in
`navigate_to_reports()` (mock the browser context, assert a new page/context is requested
per segment rather than one reused object). Do not weaken the existing retry-count/backoff
tests.

**Verification:** after merge, watch the next real 05:30 IST run — the marker should
finally advance, and commodities-`pnl` staleness should start closing. This can't be
fully proven in CI (it's a real Playwright-against-real-Kite-Console script, run standalone
outside `ramboq_api`), so note this in the PR/commit as a "watch the next live run" item,
matching how prior fixes to this same file were handled (see the 2026-12-04/2026-12-05
CLAUDE.md entries for precedent).

## Part 2 — Country-code backlog, Sprint 0 (closed) + Sprint 1

**New module:** `backend/shared/exchanges.py` — canonical registry, one row per exchange
(`NSE, BSE, NFO, CDS, MCX, BFO, NCO, BCD`), as a frozen dataclass `ExchangeSpec(code,
segment, is_fo, is_commodity)` (no `country` field yet — that's Sprint 3, out of scope this
round). Expose derived views:
- `ALL_EXCHANGES` — replaces `orders_helpers.py:_EXCHANGES` and `instruments.py:_EXCHANGES`
  (widened from 5 to 8 per the resolved drift finding above).
- `FO_EXCHANGES` — replaces `orders_place.py:_FO_EXCHANGES` and
  `actions_preflight.py:_FO_EXCHANGES` (the latter gains `BCD`, closing the safety gap).
- `COMMODITY_EXCHANGES` — replaces `base.py:_MCX_EXCHANGES`.

**Frontend/grammar copy mechanism:** generated artifact (the backlog doc's own
recommendation, §4 Q7 — the command grammar in `agents.js` needs synchronous availability,
ruling out a runtime fetch). A small backend script emits
`frontend/src/lib/generated/exchanges.json` and the enum block in
`backend/config/grammars/agent_grammar.yaml`. Wire a test that fails if either drifts from
the registry (CI diff check, not a full pre-commit hook for this round — keep it simple).

**Consumers to switch:**
- `backend/api/routes/orders_helpers.py:35`, `backend/api/routes/instruments.py:40`,
  `backend/api/routes/orders_place.py:1104`, `backend/api/algo/actions_preflight.py:123`,
  `backend/brokers/base.py:26` — replace each hardcoded tuple with a registry import.
- `frontend/src/lib/command/grammars/agents.js:291`, `frontend/src/lib/SymbolPanel.svelte`
  (exchange filter dropdown), `frontend/src/routes/(algo)/admin/settings/+page.svelte:309`
  (`GATE_EXCHANGES`) — switch to the generated JSON.

**Dead-plumbing cleanup (from the resolved Spike 0.1):**
- `frontend/src/lib/order/OrderTicket.svelte` — remove the dead `exchange`/
  `onExchangeChange`/`exchangeOptions`-as-props-to-OrderKnobsRow wiring at the
  `<OrderKnobsRow>` call site (keep `_exchange`/`exchangeOptions`'s own derivation — that's
  still live and load-bearing for submission payloads/market-hours checks, only the
  dead-control plumbing goes). Correct the stale comments at `OrderKnobsRow.svelte:3,12-15`
  and `OrderTicket.svelte:1015-1017`, `:2395-2403`, `:3874` that describe a Select which no
  longer exists.
- `frontend/src/lib/order/OrderKnobsRow.svelte` — remove the now-unused `exchange`/
  `onExchangeChange`/`exchangeOptions` destructured props entirely (confirmed zero other
  uses in the file via the spike's grep).

**Acceptance criteria (per the backlog doc, adapted to this scope):**
- Every hardcoded exchange tuple listed above is deleted and replaced by a registry import
  or the generated artifact.
- A unit test asserts the registry's `FO_EXCHANGES` equals the confirmed-correct 8-exchange
  superset (documents the `BCD` fix).
- A test asserts `ALL_EXCHANGES` is the 8-exchange superset (documents the `instruments.py`
  widening).
- With no `country` concept added yet, all existing order-placement, preflight, and
  instrument-search tests pass unchanged except where the fix itself changes behavior
  (the BCD preflight case) — that change gets its own explicit new test, not a silent
  pass-through.
- A generated-artifact drift test fails if `exchanges.json`/the grammar enum disagree with
  the registry.

**What this round explicitly does NOT do (deferred to future rounds, per the backlog
document's own sequencing):** no `country` field anywhere (Sprint 3+), no segment-map
consolidation (Sprint 2 — scheduled only after S1 has been stable in prod for a week, per
the backlog's own rule), no `exchange_schedule`/`market_special_sessions` timezone columns
(Sprint 4, HIGH risk, needs its own separate deploy), no `market_segments` namespacing
(Sprint 5, HIGH risk), no holiday-cache country-keying (Sprint 6), no frontend
timezone parameterization (Sprint 7), no broker-adapter country guard (Sprint 8 — could run
parallel to S1 but is left for the next round to keep this one reviewable), no UI
country-filtered exchange options (Sprint 9, beyond the dead-plumbing cleanup above).

## Agents

- **backend**: Priority fix (Part 1, both root causes in `kite_console_pnl_sync.py`) +
  the `backend/shared/exchanges.py` registry and all backend consumer swaps (Part 2).
- **frontend**: The generated-artifact consumer swaps (`agents.js`, `SymbolPanel.svelte`,
  `admin/settings/+page.svelte`) + the dead-plumbing cleanup in `OrderTicket.svelte`/
  `OrderKnobsRow.svelte`.
- **backend-test**: Coverage for both parts per the "Test requirement"/"Acceptance
  criteria" sections above.
- **playwright**: A spec confirming the Exchange-filter dropdown in `SymbolPanel.svelte`
  still shows its exact current option list after switching to the generated artifact (no
  behavior change for a pure refactor), and confirming the `OrderTicket`/`OrderKnobsRow`
  cleanup didn't remove anything a real user flow depends on.
- **doc**: Update `docs/audits/BACKLOG_COUNTRY_CODE_EXCHANGE.md` to mark S0/S1 as
  DONE (with the resolved decisions recorded), and add a dated CLAUDE.md entry for both the
  P&L sync fix and the new exchange registry (following this file's own established
  pattern for documenting a shared-SSOT consolidation).

## Tests

- pytest: yes
- svelte-check: yes
- playwright: yes

## Commit message

```
fix(pnl-sync): resolve chronic MTD marker stall — resource-pressure tradebook timeout + missing pnl staggered-wait
feat(exchanges): canonical exchange registry (Sprint 0+1 of the country-code backlog), fixes BCD preflight safety gap + instruments.py drift, removes dead OrderTicket exchange-select plumbing
```

## Done when

- The next live 05:30 IST Kite Console sync run advances
  `task_markers.kite_console_pnl_sync_last_mtd_end_date` for the first time since
  2026-12-03 (verify via a direct prod DB check the morning after deploy).
- Every hardcoded exchange-set/tuple in the files listed under Part 2 is gone, replaced by
  the registry or generated artifact, with no behavior change for any existing test except
  the two explicitly-intended fixes (BCD in preflight, widened `instruments.py`).
- pytest, svelte-check, and playwright all green.
- `docs/audits/BACKLOG_COUNTRY_CODE_EXCHANGE.md` reflects S0/S1 as done, with S2-S9
  explicitly still pending future, separately-scheduled rounds.
