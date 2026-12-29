# Kite Console / Dhan backfill, entry baselines, history API

Moved verbatim from CLAUDE.md on 2026-12-15 (see CLAUDE.md "Reference index"). Read when working on this area.

## Hard rules: when the daily sync runs (#138)

- The market cycle runs it (`algo/market_cycle_pnl`, stage `0800-all-open`, NSE market days, prod only). There is no other scheduler; the 05:30 spawn, the gate polling and the cycle-done marker are gone, and history below that names them is history.
- Nothing starts before the 08:00 previous-close marker (NAV double count). `cli_session_roll_refusal` keeps the same rule for CLI runs.
- Kite: 5 attempts, 30 min apart, none started at or after 22:00; the count is durable, so a restart never repeats an exhausted Console login. Dhan: one attempt.
- `entry_baseline` needs a successful Kite sync and `pnl_dhan_derive` a successful Dhan sync; the tradebook gap check and the staleness watchdog run after Kite settles, failed or not.

**Kite Console P&L, tradebook and ledger backfill — Playwright over the Kite web Console (2026-11-27)** —**Kite Console P&L, tradebook and ledger backfill — Playwright over the Kite web Console (2026-11-27)** —
Kite Connect has no historical trade or P&L report, so [scripts/kite_console_pnl_sync.py](../../scripts/kite_console_pnl_sync.py)
drives the Kite Console web UI offline. It must never place orders. It runs standalone (outside
`ramboq_api`/`ramboq_conn`); the operator owns the schedule. The module docstring is the reference for selectors.
- **Modes.** `--mode backfill` pulls all segments from `_BACKFILL_START` ([kite_console_pnl_sync.py:233](../../scripts/kite_console_pnl_sync.py#L233)).
  `--mode sync` pulls derivatives and commodities on the first trading day on or after an unsynced MCX/NFO expiry
  (`should_sync_today()`, [:1785](../../scripts/kite_console_pnl_sync.py#L1785); marker `task_markers.kite_console_pnl_sync_last_expiry_date`, [:246](../../scripts/kite_console_pnl_sync.py#L246)). Missed runs catch up.
- **CLI.** `--account`, `--segment` (`equity`/`derivatives`/`commodities`), `--ledger-only`, `--dry-run` ([:2792-2834](../../scripts/kite_console_pnl_sync.py#L2792)). Each segment gets a fresh browser.
- **Chunking and dedup.** `chunk_by_calendar_month()` ([:1832](../../scripts/kite_console_pnl_sync.py#L1832)); `resolve_sync_plan()` ([:1884](../../scripts/kite_console_pnl_sync.py#L1884), `_SYNC_RANGE_LOOKBACK_DAYS = 70` [:241](../../scripts/kite_console_pnl_sync.py#L241), 35-day fallback [:245](../../scripts/kite_console_pnl_sync.py#L245)). `ingest_rows()` ([:1547](../../scripts/kite_console_pnl_sync.py#L1547)) upserts `ON CONFLICT (account, report_type, dedup_key)`; tradebook keys on `trade_id`, P&L on (symbol, expiry, range); `build_dedup_key()` [:1423](../../scripts/kite_console_pnl_sync.py#L1423).
- **Cooloff isolation.** `KiteConsoleConnection` ([:855](../../scripts/kite_console_pnl_sync.py#L855)) uses its own cooloff file, `/tmp/ramboq_kite_console_login_cooloff.json` ([:292](../../scripts/kite_console_pnl_sync.py#L292)), never the live `_KITE_LOGIN_COOLOFF_PATH`, so neither blocks the other. Only login-step failures (`ConsoleLoginError`, [:299](../../scripts/kite_console_pnl_sync.py#L299)) arm it; scrape failures (`ConsoleStructuralError`, [:321](../../scripts/kite_console_pnl_sync.py#L321)) never do.
- **Known residual, open (not fixed).** `sync_account()` holds the live path's cross-process login lock for the whole browser login; that can outlast the 30s timeout and make a concurrent live REST re-login raise `BrokerNetworkError`. The console object also loads the live cached token on construction (inert today, harmful if a caller used it).
- **Credentials.** `load_active_kite_accounts()` ([:977](../../scripts/kite_console_pnl_sync.py#L977)) and `build_console_secrets_blob()` ([:1001](../../scripts/kite_console_pnl_sync.py#L1001)) read `broker_accounts`, never `secrets.yaml`.
- **Masking.** Full active roster registered; download names built from the masked account ([:845](../../scripts/kite_console_pnl_sync.py#L845)); diagnostics dir mode 0700 ([:341-369](../../scripts/kite_console_pnl_sync.py#L341)).
- **Alerts.** `alert_critical()` ([:1046](../../scripts/kite_console_pnl_sync.py#L1046)) logs one tagged CRITICAL then runs `_flush_and_dispatch_once()` ([:1026](../../scripts/kite_console_pnl_sync.py#L1026)), since a short-lived process never starts `log_store.run_forever()`.
- **Reconciliation.** `reconcile_against_daily_book()` ([:2627](../../scripts/kite_console_pnl_sync.py#L2627)) via `compare_pnl_groups()` ([:2505](../../scripts/kite_console_pnl_sync.py#L2505)); disagreements go to `alert_pnl_reconciliation_disagreement()` ([:2752](../../scripts/kite_console_pnl_sync.py#L2752)) → `pnl-reconciliation-alert` ([event_agents.py:2889](../../backend/api/algo/event_agents.py#L2889)), an FYI on `telegram_info`.
- **Selectors** are verified in the docstrings of `verify_logged_in()` / `navigate_to_reports()` ([:475-641](../../scripts/kite_console_pnl_sync.py#L475)).
- **Storage.** Rows in `KiteConsolePnlSync` ([models.py:2637](../../backend/api/models.py#L2637); `broker` default [models.py:2777](../../backend/api/models.py#L2777)). Raw downloads kept under `data/kite_console_downloads/` ([:231](../../scripts/kite_console_pnl_sync.py#L231)), never deleted.
- Invariant: a Console scrape never changes the live trading account's login state. The masked
  account is the only account identity written to disk, to logs, or into an alert.

**A stale CSV export from the immediately-preceding chunk blocked every commodities sync, and with
it `entry_baseline_reconcile.py` (2026-12-04)** — The daily MTD trigger's commodities tradebook chunk
CRITICAL-failed on every real run with `N row(s) have a trade_date outside the requested range`,
`N` matching the already-ingested PREVIOUS month's own row count exactly (202/179 for the two live
accounts). Because this sync never completed, `task_markers.kite_console_pnl_sync_last_mtd_end_date`
was never written, which is the marker `entry_baseline_reconcile.py` requires before it runs at all —
confirmed via a direct prod DB query (zero rows under that key) and a byte-for-byte md5 match across
all 3 retry downloads, every row dated in the prior month, zero rows in the requested month.
- **Root cause, confirmed via live diagnostics, not guessed.** Kite Console's on-page render and
  `#date_fetched_label` were already correctly showing the NEW month ("Showing page 1 (rows 1 - 20
  out of 135)", label `2026-11-01` to `2026-11-30`), while the CSV-export endpoint still served the
  PREVIOUS chunk's own file in full — not a timezone bug (dates came verbatim from Kite's own CSV,
  never locally derived) and not a `chunk_by_calendar_month()` off-by-one (the requested boundaries
  were correct; only the download's content was stale). The existing 3-attempt retry has no
  inter-attempt wait, so it could not reliably outrun this.
- **Fix, two parts, in [scripts/kite_console_pnl_sync.py](../../scripts/kite_console_pnl_sync.py).**
  (1) `validate_tradebook_rows()` gained `drop_out_of_range` (mirrors `validate_ledger_rows()`'s own
  param, `d < start` only, never `d > end`, never an unparseable date): a genuine small-MINORITY
  carried-forward prefix is filtered and logged, never fatal; when out-of-range rows are a `>=`
  majority (including the all-rows case this incident actually hit), it raises
  `StaleReportContentError` — never silently returns an empty/filtered result, which would otherwise
  let `sync_account()` mark the chunk `tradebook_confirmed_empty` and risk the pnl confirmed-empty
  fallback fabricating a zero-P&L row for a month with real trades. (2) `KiteConsoleReportsPage.
  trigger_download()` gained an `attempt`-keyed escalating wait (`exponential_backoff_seconds`,
  `_CSV_EXPORT_STALENESS_WAIT_BASE_S`/`_CAP_S` = 5s/20s) between the confirmed-fresh render and the
  download click, for tradebook/ledger only — giving the slower CSV-export endpoint real wall-clock
  time to catch up. `_ingest_one_report()`'s except clause now also catches `StaleReportContentError`
  (a `ConsoleStructuralError`, not a `ReportValidationError`), so this failure mode degrades one
  chunk only, never aborts the rest of that account's segments.
- **Not independently confirmed against Kite's own undocumented CSV-regeneration latency** — the
  5s/20s values are a reasoned estimate from the real retry-interval evidence (~1.8s apart, stale for
  5-10s across fresh page loads), not a timed measurement of exactly how long the endpoint needs.
  **Watch the next real 05:30 IST run**: commodities tradebook `[KITE-CONSOLE-SYNC] ... attempt N/3`
  lines should now show attempt 2 or later succeeding (not 3/3 exhausted), and
  `task_markers.kite_console_pnl_sync_last_mtd_end_date` should appear in `settings` afterward. If the
  wait proves insufficient, raise `_CSV_EXPORT_STALENESS_WAIT_BASE_S`/`_CAP_S` rather than reintroducing
  a blanket retry-count increase.
- Tests: `backend/tests/test_kite_console_pnl_sync.py` — `TestValidateTradebookRowsDropOutOfRange`,
  `TestSyncAccountTradebookDropOutOfRangeWiring`, `TestTriggerDownloadStalenessWait`,
  `TestScrapeOneChunkStaleTradebookRecovery` (full real-incident shape: recovers once a later attempt
  returns fresh content; still fails loud, never silently swallowed, if every attempt stays stale).
- Invariant: a tradebook chunk's stale-content detection must distinguish a genuine small-minority
  carried-forward prefix (filter, never fatal) from a majority/all-stale download (raise loud, never
  silently treated as "nothing to ingest this month") — and either outcome degrades one chunk only,
  never the rest of an account's sync or the completion marker a later, genuinely clean run would need
  to write.

**A pnl-only segment failure (Playwright navigation timeout on `commodities/pnl`) was blocking the
MTD marker — and with it `entry_baseline_reconcile.py` — indefinitely (2026-12-05)** — Confirmed live
incident, distinct from the 2026-12-04 stale-CSV entry above: tonight's run had every tradebook and
ledger chunk for both accounts succeed (on retry), but `commodities/pnl` for one account exhausted all
3 attempts navigating to `console.zerodha.com/reports/pnl` (`Locator.wait_for: Timeout 45000ms
exceeded`). `main()` previously called `mark_mtd_synced_through()` only when `exit_code == 0` for the
WHOLE run — every segment, every account, including `pnl` — even though `entry_baseline_reconcile.py`
(the marker's only real consumer) filters strictly on `report_type == "tradebook"` and never reads
`pnl` rows at all. A single flaky P&L-page load therefore permanently stalled the entry-baseline
backfill, day after day, with no way to recover short of a fully-clean run across every
account/segment/report-type combination.
- **Fix, in [scripts/kite_console_pnl_sync.py](../../scripts/kite_console_pnl_sync.py).** `SyncOutcome`
  gained `ok_tradebook_ledger: bool | None = None`, set from the non-pnl subset of `segment_errors`
  inside `sync_account()`'s own per-chunk loop (the loop already knows each chunk's `report_type`
  directly — never parsed back out of a rendered label string). `None` (the default) auto-mirrors `ok`
  via `__post_init__`, so every pre-fix call site/test that doesn't know about the new field keeps the
  exact old all-or-nothing semantics; only the real segment-loop return sets it explicitly to the
  finer-grained value. `main()`'s marker-advancement logic was extracted into
  `_advance_sync_mode_markers()` (also fixes a C(20)→D(24) CC-gate regression the new branch would
  otherwise have caused): on a fully clean run (`exit_code == 0`) both markers and reconciliation
  advance exactly as before; on a run where `exit_code != 0` but every account's
  `ok_tradebook_ledger` is True (tradebook+ledger clean, only `pnl` failed somewhere), ONLY the MTD
  marker advances — the expiry marker and `_run_reconciliation_and_alert()` (which DOES need real pnl
  ground truth) stay gated on the stricter, unchanged `exit_code == 0`. Ledger stays in the
  "must-succeed" set alongside tradebook — conservative, since nothing proves it's safe to exclude;
  only `pnl` was proven unnecessary for this marker's one consumer.
- **Why not just remove `entry_baseline_reconcile.py`'s dependency on this marker instead?**
  Considered and rejected: that dependency is the deliberate guard against reading tradebook data for
  a day its own sync hasn't confirmed complete — this job permanently skips a transition
  (`skipped_no_trade`) once it finds no matching trade and never revisits that day once its cursor
  passes it, so reading mid-sync/unconfirmed data risks a permanent false-negative for a trade that
  simply hadn't synced yet. Narrowing the marker's OWN gating (this fix) restores forward progress
  without reopening that risk.
- Tests: `backend/tests/test_kite_console_pnl_sync.py` — `TestSyncOutcomeOkTradebookLedgerDefault`,
  `TestSyncAccountOkTradebookLedgerWiring`, `TestMtdMarkerPnlOnlyFailureFix`.
- Invariant: the MTD marker (`task_markers.kite_console_pnl_sync_last_mtd_end_date`) advances whenever
  every account's tradebook+ledger data for this run came in clean, independent of whether an
  unrelated `pnl` chunk failed. The expiry marker and the daily_book reconciliation stay gated on the
  stricter, full-run `exit_code == 0` — this fix only ever narrows what can block the MTD marker
  specifically, never the other two.

Full incident history: CLAUDE_HISTORY.md.

**Dhan historical trade and ledger backfill — REST SDK, not a browser (2026-11-27)** —
[scripts/dhan_pnl_sync.py](../../scripts/dhan_pnl_sync.py) mirrors the Kite Console backfill's mode, CLI and table, but calls Dhan's
REST endpoints (`Statement.get_trade_history`, `Statement.ledger_report`; [dhan_pnl_sync.py:7-12](../../scripts/dhan_pnl_sync.py#L7)).
- **Shared token, by design.** It never builds its own `DhanConnection`: Dhan allows one active token per source IP, so a second
  session would invalidate conn_service's live token. It calls `Connections().rebuild_from_db()` once and resolves accounts via
  `backend.brokers.registry.get_broker()` ([dhan_pnl_sync.py:14-39](../../scripts/dhan_pnl_sync.py#L14)).
- **Adapter methods.** `DhanBroker.funds_ledger()` ([dhan.py:1007](../../backend/brokers/adapters/dhan.py#L1007)),
  `ledger_entries_raw()` ([:1037](../../backend/brokers/adapters/dhan.py#L1037)), `trade_history()` ([:1092](../../backend/brokers/adapters/dhan.py#L1092)). The SDK ledger call is `ledger_report` (not `get_ledger_report`; commit `198277260`) in [dhan.py:1013-1020](../../backend/brokers/adapters/dhan.py#L1013) and [:1073](../../backend/brokers/adapters/dhan.py#L1073).
- **Deploy coupling.** These live in `backend/brokers/`: they need a prod deploy with `CONN_TOUCHED`. Against a stale conn_service
  every account fails with a clean `BrokerError` ([dhan_pnl_sync.py:41-51](../../scripts/dhan_pnl_sync.py#L41)).
- **Scope.** Only `tradebook` and `ledger` rows; Dhan has no P&L-statement endpoint, so `report_type='pnl'` is never produced.
- **Unverified against a live account** (no credentials at build time). Client-id key spellings are scrubbed by
  `_dhan_scrub_client_id()` ([dhan_pnl_sync.py:61-67](../../scripts/dhan_pnl_sync.py#L61)).
- **Known defect, open (not fixed).** When a lot size is uncached, `_normalise_trades()` falls back to a raw quantity that may be in
  lots, not contracts, logging only a WARNING ([dhan_pnl_sync.py:476-488](../../scripts/dhan_pnl_sync.py#L476)).
- Invariant: a Dhan backfill never opens a second session against the live Dhan token. Its rows
  carry `broker='dhan'` in the shared table.

Full incident history: CLAUDE_HISTORY.md.

**Daily MTD (month-to-date) refresh — the current month's realized P&L is now kept fresh every
05:30 IST wake-up, for every segment including equity, independent of the expiry trigger
(2026-12-03)** — Before this, `scripts/kite_console_pnl_sync.py --mode sync` (already piggybacked
onto the 05:30 wake-up via `background.py:_daily_pnl_sync_cycle()`/`_spawn_daily_pnl_sync()`) did
nothing at all unless an NFO/MCX expiry trigger was due that day (`should_sync_today()`), and even
then its range ended at the EXPIRY DATE, never extended through "yesterday" — so an in-progress
month's own P&L (the "Historical Performance" MTD row) only ever advanced on an expiry morning,
and `equity` (which has no expiry concept — `_SEGMENT_FOR_EXCHANGE` never maps anything to it) had
no ongoing trigger at all, only the one-time `--mode backfill`.
- **Two independent plans, unioned, one login.** `resolve_combined_sync_plan(today)`
  ([kite_console_pnl_sync.py](../../scripts/kite_console_pnl_sync.py)) builds the pre-existing,
  UNCHANGED `expiry_plan` (`resolve_sync_plan()`, still never includes `equity`) AND the new,
  always-on `mtd_plan` (`build_mtd_plan()`, every segment including `equity`), then merges them via
  `_union_plans()` (min start, max end per segment — the identical union rule `resolve_sync_plan()`
  already uses for two exchanges sharing one segment). A segment due for BOTH reasons on the same
  morning gets exactly ONE merged range and ONE `sync_account()` call/Console login, never two.
  `main()`'s `sync` branch calls this instead of the old bare `should_sync_today()` early-return;
  `backfill` is untouched.
- **`end` is the last COMPLETED trading session, never bare `today - 1`.** `resolve_mtd_end_date()`
  reuses `backend.api.routes.brokers._last_completed_trading_session_date()` — the SAME NSE-
  calendar floor-walk the closed-hours books-refresh path already uses — never a second,
  independently-invented derivation. This lets a weekend/holiday morning skip the Console login
  entirely (see the marker below) instead of doing a pointless re-login for a day that can only
  reproduce yesterday's own already-ingested content.
- **`build_mtd_plan(end, last_mtd_synced)`** is pure: `start = end.replace(day=1)` anchors the
  range to the CALENDAR MONTH OF `end`, never of "today" — critical at a month rollover, where
  `end` is still the prior month's own final trading day; anchoring to today's month would hand
  `chunk_by_calendar_month()` an inverted range that silently returns `[]`, dropping the prior
  month's last trading day from ever being pulled. Returns `{}` once `end <= last_mtd_synced` — a
  resource optimisation only (skip the browser login), never a correctness requirement: a genuine
  re-pull of the same (account, segment, `pull_range_start`) is always safe per
  `_pnl_ranked_latest_subquery()`'s own "latest `pull_range_end` wins" rule, and both
  `_find_pnl_duplicate_groups()`/`_assert_pnl_not_cross_run_duplicate()` already exclude same-
  `pull_range_start` batches from the duplicate-content check.
- **Separate marker.** `task_markers.kite_console_pnl_sync_last_mtd_end_date`
  (`load_last_mtd_synced_through()`/`mark_mtd_synced_through()`) — deliberately NOT
  `_SYNC_MARKER_KEY`. `main()` advances each marker only when ITS OWN trigger actually contributed
  to that run's plan: advancing the expiry marker on an MTD-only morning would corrupt
  `should_sync_today()`'s own catch-up logic for a future missed expiry cycle; the backfill branch
  now also advances the MTD marker on success (mirroring the pre-existing expiry-marker-on-backfill
  efficiency fix), so the first MTD-only run right after a backfill doesn't immediately re-pull the
  current month.
- **Reconciliation now effectively runs every weekday morning**, not only on an expiry morning —
  `_run_reconciliation_and_alert()` fires whenever either `expiry_plan` or `mtd_plan` contributed.
  This is an accepted, beneficial side effect (daily ground-truth checking), not a regression.
- **Dhan is explicitly OUT of scope — already fully covered by a DIFFERENT, pre-existing
  mechanism.** `scripts/dhan_pnl_sync.py`'s default `--mode sync` already runs unconditionally,
  daily, with no expiry gate (added 2026-12-01). But Dhan never writes `report_type='pnl'` (only
  `tradebook`/`ledger`/`pnl_derived` — see the Dhan entry above), and
  `get_pnl_by_account_month()`/`get_accumulated_pnl()` filter strictly on `report_type == "pnl"`
  (`pnl_history.py`). So Dhan accounts are, and remain, structurally absent from the MTD/account-
  month table regardless of this change — flagged for the operator, not a defect this feature
  introduces or could fix without a much larger redesign (Dhan has no P&L-statement endpoint at
  all).
- **Known residual, flagged not fixed: login-lock contention becomes a daily event.** Per the
  "Cooloff isolation" bullet above, the Console login holds the SAME `_cross_process_login_lock()`
  file lock the live REST path's `get_kite_conn()` uses, for the whole browser login — previously
  only a concern on an expiry morning, now potentially every weekday morning. `ramboq_api`'s own
  in-process 05:30 token-refresh block (`background.py`, inside `_hr_run_once()`) is a no-op under
  `RAMBOQ_USE_CONN_SERVICE=1` (the deployed default), so the realistic contention is with
  `ramboq_conn`'s own lazy/on-demand Kite login, not with this process. Not fixed in this change —
  monitor for `BrokerNetworkError`-shaped failures around 05:30 if this becomes a real problem.
- Tests: `backend/tests/test_kite_console_pnl_sync.py` — `TestBuildMtdPlan`, `TestUnionPlans`,
  `TestMtdMarkerPersistence`, `TestResolveCombinedSyncPlan`,
  `TestExpiryMarkerNeverAdvancesOnAnMtdOnlyDay`, `TestResolveMtdEndDate`, plus the pre-existing
  `TestGetPnlByAccountMonth::test_in_progress_month_resynced_three_times_counts_once` (already
  proves the exact "daily growing `pull_range_end`, latest wins" shape this trigger produces, on
  the real `_pnl_ranked_latest_subquery()` — no change was needed there).
- Invariant: on any given morning, a segment due for both the expiry trigger and the MTD trigger
  gets exactly one merged plan entry and one Console login. Each marker advances only when its own
  trigger genuinely contributed. `build_mtd_plan()`'s range is always anchored to the calendar
  month of its own `end`, never of "today".

Full incident history: CLAUDE_HISTORY.md.

**History API and MCP tools — historical order, trade, funds and Console P&L read surfaces (2026-11-27)** —
[backend/api/routes/history.py](../../backend/api/routes/history.py) exposes GET routes under `/api/admin/history/`, gated by `view_audit`:
`/orders` ([:882](../../backend/api/routes/history.py#L882)), `/trades` ([:935](../../backend/api/routes/history.py#L935)),
`/funds` ([:988](../../backend/api/routes/history.py#L988)), `/realized-pnl` ([:1053](../../backend/api/routes/history.py#L1053)),
`/tradebook` ([:1108](../../backend/api/routes/history.py#L1108)), `/ledger` ([:1178](../../backend/api/routes/history.py#L1178)),
`/pnl-summary` ([:1234](../../backend/api/routes/history.py#L1234)).
- **Name clash.** `/trades` and `/funds` are `daily_book` snapshots; the Console data is `/tradebook` and `/ledger` ([history.py:28-34](../../backend/api/routes/history.py#L28)).
- **Sources.** `/realized-pnl` and `/pnl-summary` go through `get_accumulated_pnl()` ([kite_console_pnl_sync.py:2351](../../scripts/kite_console_pnl_sync.py#L2351)).
- **`broker` filter.** `/realized-pnl` and `/pnl-summary` accept only `kite` or no value; other values return empty until `get_accumulated_pnl()` gains a `broker` kwarg ([history.py:39-50](../../backend/api/routes/history.py#L39)).
- **MCP tools.** Seven read tools in [kite_server.py](../../backend/mcp/kite_server.py): `get_order_history` ([:955](../../backend/mcp/kite_server.py#L955)),
  `get_trade_history` ([:1007](../../backend/mcp/kite_server.py#L1007)), `get_funds_history` ([:1049](../../backend/mcp/kite_server.py#L1049)),
  `get_realized_pnl_history` ([:1083](../../backend/mcp/kite_server.py#L1083)), `get_historical_tradebook` ([:1136](../../backend/mcp/kite_server.py#L1136)),
  `get_historical_ledger` ([:1198](../../backend/mcp/kite_server.py#L1198)), `get_pnl_summary` ([:1253](../../backend/mcp/kite_server.py#L1253)). None needs a confirm token.
- **Reconciliation is pushed, not pulled.** Disagreements reach the operator via `pnl-reconciliation-alert` ([event_agents.py:2889](../../backend/api/algo/event_agents.py#L2889)); these endpoints never report it.
- Invariant: the GET routes never write. Every row a route returns is already in an audited table.

Full incident history: CLAUDE_HISTORY.md.


**`fo_entry_baselines` — real underlying price captured at F&O fill time; model_price for same-day legs + real payoff-clip order overlay (2026-12-03)** — A new standalone table (`backend.api.models.FoEntryBaseline`) records the underlying's real market price at the moment of EVERY qualifying option-OR-future fill — opens, adds, reduces and closes alike, any exchange — solving two gaps that share one missing input.
- **Capture — one choke point, no open/close filter at write time.** `orders_postback.py:_pb_write_ledger_fills(..., source=...)` (4 call sites: `_pb_event_kite`, `_sync_algo_order_rows`, `chase.py` terminal-fill, `orders_helpers.py` broker-truth reconcile) builds a plain-primitive spec per filled row and calls `entry_baseline.schedule_entry_baseline_capture()` — a plain SYNC function (mirrors `_pb_schedule_followup_verify`) that fire-and-forgets one `asyncio.create_task(_capture_one(spec))` per spec, tracked in a module-level strong-ref set so a task can't be GC'd mid-await. **Deliberately no `intent == "close"` skip** — the plan's original design (capture only opens, selected by side at read time) was broadened mid-build on explicit operator correction: every fill on an underlying's F&O book is captured, because the payoff-clip consumer needs the real order that caused EVERY transition, not just an opening one.
- **`_capture_one(spec)`** (`backend/api/algo/entry_baseline.py`) skips entirely on `mode != "live"` (sim/paper prices are fabricated), `fill_price <= 0`, `quantity <= 0`, or a symbol that parses as neither `opt` nor `fut`. Otherwise it ALWAYS inserts a row (`INSERT ... ON CONFLICT (algo_order_id) DO NOTHING` — `algo_order_id` is the idempotency key) with order-shape fields (`account`/`symbol`/`exchange`/`side`/`quantity`/`fill_price`) always populated; `underlying_exchange`/`underlying_symbol`/`underlying_price` are NULLABLE and resolved separately:
  - **Future → its own `fill_price` IS the underlying reference, no second fetch, any exchange.** This mirrors this codebase's own established convention (`positions.py:_model_price_futures_leg`'s "a future's basis to spot is assumed constant", applied there to every exchange already) — confirmed, not assumed, before implementing. No staleness gate applies (nothing is fetched late).
  - **Option → anchor via `option_underlying_quote_key()` + one batched `get_market_data_broker().quote()` call**, gated by a 180s staleness guard on `filled_at` (a late capture — e.g. from the 5s postback-followup or chase-reconcile paths — must never be calibrated against a spot fetched long after the real fill). On ANY failure (stale, no anchor, quote error) the row is STILL inserted with the spot fields left `None` — the order-shape fields are useful to the payoff-clip consumer even with no resolved spot.
- **Read-side, one shared function, two different selection rules on top of it.** `entry_baseline.fetch_entry_baseline_rows(session, keys: set[(account, symbol, session_date)])` — deliberately NOT keyed by exchange (a flat→nonzero leg's in-memory state dict in `payoff_clip.py` seeds `exchange=""` for a brand-new leg, so an exchange-inclusive key would silently miss exactly that case; `daily_book`'s own unique constraint is `(date, account, kind, symbol)` — no exchange either, same precedent) — returns ALL matching rows per key, sorted most-recent-`filled_at`-first.
  1. **Consumer 1 — `positions.py:_enrich_model_day_pnl`'s new entry-baseline tier**, for an option leg that fails `_model_leg_has_resolved_baseline()` (no `daily_book` settlement baseline — opened/added-to THIS session). `_model_resolve_entry_map()` scopes the lookup to `session_date_of(ref)` (the row-anchored trading session, matching `anchor_ts`'s closed-hours convention — never wall-clock `date.today()`), `_model_flatten_entry_rows()` collapses to one row PER SIDE (most recent), and `_model_resolve_leg_baseline_inputs()` picks the entry-baseline tier only when the daily_book tier didn't resolve, keyed at read time on `(account, tradingsymbol, side)` where `side` is the row's CURRENT qty sign. **This one rule** — unchanged from the original narrower plan, confirmed still correct once capture broadened to every fill — excludes a same-day reducing/closing fill (its side is opposite the resulting position's sign), gives a fresh baseline on same-day scale-out-then-reopen (newer `filled_at` wins), and self-corrects a reversal, with zero extra bookkeeping. Fixed in the same change: `_enrich_model_day_pnl`'s blanket `if not S_base_map: return` (which skipped the WHOLE per-leg loop, this new tier included, whenever every leg opened today) is now `if not S_base_map and not entry_map: return`.
  2. **Consumer 2 — `payoff_clip.py`'s order overlay + chart spot marker, for EVERY transition frame, not only "today"'s.** `_enrich_frames_with_order_overlay(session, frames)` runs as ONE extra batched post-processing pass inside `reconstruct_position_timeline()`'s already-open session, AFTER both `_build_history_frames()` (left completely pure/I-O-free, unchanged) and the "today" block — it unions every frame's own `changed_legs`' `(account, symbol)` keys against that frame's own `as_of` day into one query. Because the key is EXACT (`account, symbol, session_date` — the frame's own real day), every returned row genuinely IS one of that frame's real fills; **no heuristic is needed to decide "which fill caused this frame"** — this generalizes cleanly to both the live "today" frame and any ordinary historical trading day going forward from whenever this feature shipped (a day from before has nothing captured, by construction — the table starts empty). `TimelineFrame` gained `order_overlay: list[dict]` and `entry_spot: Optional[float]`, both `[]`/`None` when no capture matched (every frame from before this feature existed, or a capture miss).
  - **Overlay shows the ORDER, not the resulting position** — an explicit operator correction mid-build. `_build_transition_rows(changed_legs, order_overlay)` prefers `order_overlay` when non-empty — `_build_order_overlay_rows()` renders `{symbol, qty (the TRADE size signed by side, never resultant position qty), avg_cost (the FILL price, never a resultant average), side, account, kind:"order"}` — and falls back to the EXACT pre-existing position-shaped rows (byte-identical, no `kind` key at all) when empty. `_format_transition_row()`/`_draw_transition_overlay()` branch on `row.get("kind") == "order"` to render "SIDE qty @ ₹price" vs. the prior "qty ±N avg ₹X SIDE account" line and a "Order this frame:" vs. "Position change this frame:" header.
  - `render_frame_curve(legs, changed_legs=None, entry_spot=None, order_overlay=None)` overrides `_resolve_curve_spot()`'s result with `(entry_spot, True)` ONLY when that resolution was NOT already real — a real futures LTP always wins, confirmed by a dedicated test. `entry_spot`/`order_overlay` thread through the one call site in `derivatives.py`.
- **Masking.** `fo_entry_baselines.account` is raw (like `AlgoOrder.account` elsewhere); `_build_order_overlay_rows()` masks via `mask_account()` before anything reaches `_build_frame_figure()`, same guarantee this module's other masked-account callers already give. Consumer 1 reads the raw account directly off `PositionRow` before any masking pass (`_enrich_model_day_pnl` runs before the route-level mask/scope step — confirmed by reading `_fetch()`'s own call order, not assumed).
- **Explicitly deferred, not part of this change:** reusing `daily_book`/`ohlcv_daily` to give a PRE-feature historical frame (one from before this table existed) a real spot too — `ohlcv_daily` is populated only opportunistically, so that fix would make the spot marker flicker in and out across a clip's frames, a separate tradeoff not bundled here. Also deferred: no retention policy was set for this new, now-higher-volume (every fill, not just opens) table — an operator decision for a later pass.
- **Known residual, not fixed:** an orphan-matched postback (`_create_postback_orphan_row`) returns before `_pb_write_ledger_fills` runs, and paper-mode/non-live fills never reach it either — these legs simply keep today's existing degraded behavior (null `model_price` / placeholder spot), same "missed capture = today's behavior" principle applied everywhere else in this feature.
- Tests: `backend/tests/test_entry_baseline.py` (capture skip branches, futures-own-price convention for both MCX and NFO, staleness guard nulls spot but keeps the order-shape row, idempotency, read-side key scoping incl. the exchange-less-key regression), `backend/tests/test_orders_postback.py::TestPbWriteLedgerFillsSchedulesEntryBaselineCapture`, `backend/tests/test_positions_model_day_pnl_per_row.py` (`TestModelResolveLegBaselineInputs`, `TestModelFlattenEntryRows`, `TestEnrichEndToEndEntryBaselineTier` incl. the `S_base_map`-empty-but-`entry_map`-present regression and the stale-yesterday-row exclusion), `backend/tests/test_payoff_clip.py::TestOrderOverlayAndEntrySpotWiring` + `TestEntryBaselineOrderOverlayEndToEnd` (today AND historical frames, futures-LTP-always-wins, byte-identical fallback).
- Invariant: a captured row's order-shape fields (side/quantity/fill price) are available whenever `mode == "live"` and the fill is a real F&O trade, regardless of whether the underlying spot ever resolved. The underlying-spot fields are populated from the future's OWN price with no second fetch, or from a freshness-gated option quote — never fabricated, never a stale late-fetched value presented as "at fill time". A captured row is matched to its consumer by an EXACT key (account+symbol+session_date for the clip; account+symbol+side for the same-session model-price tier) — never a fuzzy/best-effort match for a real-money-adjacent display.

**`entry_baseline_reconcile.py` — day-level backfill for the live-capture gap: historical pre-AlgoOrder trades AND ongoing outside-platform (manual Kite app) trades, one mechanism (2026-12)** — The live capture above only ever sees a fill that passed through this platform's own order-tracking flow. Confirmed, real gap: 37% of historical F&O trades (683 of 1,860, via `broker_pnl_history` tradebook rows vs `algo_orders` row counts for the two Kite accounts) predate the first `AlgoOrder` row ever created (2026-06-18) and never will have one; the operator confirmed trades are ALSO still placed manually via the Kite app directly, ON AN ONGOING BASIS — so this gap never closes on its own. Both are the same gap (a real fill with no `AlgoOrder` row), closed by one mechanism.
- **Unit of work is a POSITION-CHANGE TRANSITION, never a raw tradebook trade/fill row** (2026-12 operator correction to this feature's original per-fill design). A transition (e.g. "opened 50 lots of X") can be composed of several individual trades — partial fills, or several orders placed in quick succession; writing one row per raw trade would put multiple baseline rows in competition for what `payoff_clip.py` considers a single transition frame. `entry_baseline_reconcile.py` instead REUSES `payoff_clip.py`'s own transition-detection machinery WHOLESALE — `reconstruct_position_timeline()` / `TimelineFrame` (the exact day-over-day `daily_book` diff the clip's own rendering path already performs), never a reimplemented parallel diff — and writes exactly ONE `fo_entry_baselines` row per detected transition, using the LAST contributing Kite tradebook trade's own timestamp as the capture moment (reusing `payoff_clip.py`'s already-tested `_tradebook_event_timestamp()`/`_tradebook_event_price()` — the `raw_row['order_execution_time']` parse — rather than a second parser). `quantity`/`side` come from the `daily_book` qty delta (`curr_qty - prev_qty`, in CONTRACTS by construction — never tradebook quantity, which can be in MCX lots), replayed from `reconstruct_position_timeline()`'s own returned `frame.legs` sequence (`_tr_build_qty_history()`). An avg_cost-only change with zero qty delta (e.g. a devolvement cost-basis rebase) is skipped — nothing to anchor a fill price to.
- **Idempotency key is the transition's own identity, never `trade_id`.** `FoEntryBaseline.reconcile_key` (new nullable, UNIQUE column) is `f"{account}|{symbol}|{session_date.isoformat()}"` — the SAME triple the table's own read-side index already keys on — via `ON CONFLICT (reconcile_key) DO NOTHING`. `algo_order_id` is now nullable (its own UNIQUE constraint unchanged; Postgres/SQLite both treat every NULL as distinct, so any number of reconcile-path NULL rows coexist without colliding with each other or a real live-path row). `trade_id` (new nullable, NOT unique) is stored too but is PURELY FORENSIC — a late-posted trade on a re-sync can change which trade was "last" for an ALREADY-captured transition without the transition itself being new, so keying dedup on it would wrongly re-insert.
- **A transition with NO matching tradebook trade is skipped, permanently** — correctly: a settlement/devolvement/expiry-forced qty change has no real trade behind it, so it is not tradebook-reconcilable at all, and this module never revisits a day once its window's resume cursor has passed it.
- **Scope: Kite only.** `_tr_kite_accounts()` filters `broker_accounts.broker_id IN ('zerodha_kite', 'kite')`; non-Kite (Dhan/Groww) accounts are counted and logged once per run (`[ENTRY-BASELINE-RECONCILE] N non-Kite account(s) out of scope ... Dhan's historical_data() is unwired and Groww has no tradebook rows`) — never a silent no-op, matching this codebase's convention of explaining a deliberate gap.
- **Batch pacing and the stall/starvation fix — two rounds of post-review correction.** `DEFAULT_BATCH_SIZE = 80` (account, symbol, transition-day) candidates per daily run. Detection is windowed per F&O root at `_WINDOW_DAYS = 25`: `reconstruct_position_timeline()`'s frame grain is at most ONE frame per CALENDAR DAY (`payoff_clip.py:_build_history_frames()`), so a 25-day window plus the seed frame is 26 frames, comfortably under `payoff_clip.MAX_FRAMES` (30) — chosen specifically so `FrameCapExceeded` can never trip in normal operation (defended anyway: on that exception the resume cursor is left unmoved and retried next run). A per-root resume cursor (`task_markers.entry_baseline_reconcile_cursor_<root>`, same DB-backed pattern as `_edb_marker_date()` in `background.py`) survives a restart; a root with no real history at all is marked caught-up-through-yesterday.
  - **Round 1 fix — advance only past what's genuinely done.** The original design charged budget per leg while only ever advancing the cursor per whole window, so a root whose 25-day window held more changed legs than one run's budget could never complete, and since roots are iterated in one shared budget in sorted order, a stalled root silently starved EVERY root after it, EVERY run — defeating the "ongoing outside-platform trade" half of this feature's own purpose.
  - **Round 2 fix — a FULLY-completed window must advance to its own END, never just its last real transition's own date.** The round-1 fix's first draft had `_tr_process_window()` return the last FRAME's own `as_of` on EVERY exit path, including full completion — so a root that opens, closes, then goes quiet for longer than one 25-day window got its cursor stuck at the close date FOREVER (the next window's own frames would just be an empty/seed-only re-scan of the same stuck date, never advancing), meaning a genuinely new transition (an ongoing manual trade) landing well past that window could never be reached by any later run. Fixed: `_tr_process_window()` returns `(ok, safe_through)` where, on full completion (no budget exhaustion, no broker error anywhere in the window — including the common case of ZERO real transitions), `safe_through = end` (the window's own end); on an early exit, `safe_through` is the last REAL transition frame (never a seed frame, which represents the carried-forward baseline, not a new transition) that completed before the exit. `_tr_process_root()` writes the cursor to `safe_through` either way, never past it.
  - **Frame-boundary budget check.** The budget check sits at each frame's own START, never mid-frame — a frame already in progress always runs to completion (can push `budget[0]` below zero), so a single day with MORE changed legs than the whole per-run budget still finishes in one pass rather than never completing.
  - **Tradebook-sync-lag safety.** Capped at `min(yesterday, synced_through)` — see the dedicated bullet immediately below; the resume cursor can never advance past a day whose own tradebook data the sync script hasn't actually confirmed complete yet.
- **Tradebook-sync-lag cap, and the cross-process cache-staleness fix underneath it.** `_run_pnl_sync_step()` (`background.py`) swallows a launch failure, timeout or non-zero exit and only logs CRITICAL — it never raises — so this job runs regardless of whether the Kite Console sync step it follows actually succeeded (confirmed real incident: killed at its then-900s cap mid-run, 2026-12-03). Without a cap, a `daily_book` transition whose own tradebook rows haven't synced YET reads identically to a genuine settlement-only change (`skipped_no_trade`, permanently, since the cursor then advances past it). Fixed: caps `yesterday` at `min(yesterday, synced_through)`, reading the SAME "month to date synced through" marker (`task_markers.kite_console_pnl_sync_last_mtd_end_date`) the sync script's always-on MTD plan advances only on real success; a missing marker skips the WHOLE run. **The marker read is a DIRECT, single-key `settings` table SELECT, never `settings.get_string()`.** Confirmed by reading `settings.py`: `_CACHE` is populated once at `ramboq_api` boot and refreshed only on a SAME-process `/admin/settings` PATCH — never on a write made by the Kite sync script, which runs as a SEPARATE, short-lived OS subprocess (the exact cross-process trap `kite_console_pnl_sync.py:load_last_synced_through()`'s own docstring already documents, in the opposite direction). Reading via `get_string()` here would silently serve a value frozen at `ramboq_api`'s last boot/cache-reload for the rest of that process's life, falling further behind reality every day the sync script actually advances the marker. A full `settings.reload_cache()` was considered and rejected — it clears and rebuilds the ENTIRE process-global `_CACHE`, introducing a brief empty-cache window for every OTHER concurrent request in the live API process; a single-key SELECT has no such side effect. Verified live on prod (2026-12-03): no `task_markers.kite_console_pnl_sync_last_mtd_end_date` row exists yet at all (the Kite Console sync's first-ever clean run hadn't completed), so this job currently skips entirely on prod — correct, safe behavior for the real current state, not a test artifact.
- **A RAISED broker exception defers; a broker-health PROBE closes the real dead-code gap (fourth review round — the earlier rejection of a probe was itself wrong, corrected here with evidence).** `_tr_resolve_option_underlying()` distinguishes a RAISED exception from `get_or_fetch_intraday()` from a genuinely empty `[]` result; only the latter is treated as a candidate definitive miss. **Verified against the real implementation:** `IntradayStore._broker_fetch()`/`_fetch_raw_intraday()` (`intraday_store.py`) both wrap `broker.historical_data()` in their own `try/except: return []`/`None`, so `get_or_fetch_intraday()` never actually raises for a Kite token-rollover/auth/network/rate-limit failure — a bare exception-based defer alone is dead code for that risk.
  - **The probe, built this round.** `_tr_probe_broker_health(probe_cache, root, exchange)` is tried on an empty-bars result, memoized ONCE PER EXCHANGE per run: resolves the root's own CURRENT front-month future via `symbol_resolver.list_active_futures(root, exchange, limit=1)`, then makes ONE real `get_or_fetch_intraday(..., bypass_cache=True)` call against it for yesterday. An empty/failed probe → `had_broker_error=True` (defer, no insert). A real probe result → the leg's own empty result is a genuine, definitive miss (null-spot insert proceeds). An empty-instruments-cache probe result (`list_active_futures` returns `[]`) is treated as "can't tell" and stays silent (healthy=True) rather than wrongly blaming the broker.
  - **The earlier rejection was WRONG, and corrected after re-reading the real code, not re-asserted.** The original reasoning ("this job runs before the 08:30 IST instrument-cache warm, so a probe could fail spuriously") does not hold: `_get_today_token_map()` (`routes/quote.py:1033`) is LAZILY self-populating on a cold cache — Tier 3 makes a real, synchronous `broker.instruments()` walk when nothing is warm yet; it does not depend on the separate 08:30 pre-warm having already run. An empty probe result at this job's early run time is therefore real evidence of a genuine broker/token problem, not a cache-timing artifact — exactly the opposite of what the earlier draft assumed before this was checked.
  - Kite's own adapter already rate-limits `historical_data()` via `_KITE_RATE_LIMITER` (`backend/brokers/adapters/kite.py`), so no extra throttling was added for the probe's own call.
- **Three genuinely environmental conditions now defer instead of permanently skipping (fourth review round).** `_tr_row_already_exists()` returns `Optional[bool]` — `None` on a query error is a DEFER signal, distinct from both `True` (exists) and `False` (doesn't); `ON CONFLICT (reconcile_key)` already prevents a duplicate insert if the row genuinely does exist, so deferring on an error here is always safe. `_tr_resolve_last_trade()` returns `(resolved_or_None, had_error)` — `had_error=True` for a tradebook-query exception (a DB blip, not a genuine "no trade" answer) AND for the account's own mask-registration being momentarily unavailable (belt-and-suspenders: a live `ramboq_api` log grep (`grep -ohE '[A-Z]{1,2}[0-9]?####' .log/api_error_file*`) confirms registration already agrees with the Kite sync script's own masks for both tracked accounts today — `ZG####`/`ZJ####`/`D1####` observed on both sides — so this is defensive, not a known-live gap).
- **Account-mask mismatch risk — investigated and REFUTED by direct live evidence, not assumed either way.** A real concern was raised: `broker_pnl_history.account` stores `ZG####`/`ZJ####` (prod-confirmed), which LOOKS like `mask_account()`'s own top-docstring's stale example of the "always-ordinal" shape (`Z1####`/`Z2####`). Read `register_accounts()`'s REAL, current algorithm in full (`utils.py`): it preserves the natural first-2-char prefix VERBATIM when there is no collision across the full registered roster, and falls back to broker-letter+ordinal ONLY on a genuine prefix collision (e.g. Dhan's two `DH*` accounts → `D1####`/`D2####`). `ZG0790`/`ZJ6294` never collide on their own 2-char prefixes regardless of what else is registered alongside them, so `ZG####`/`ZJ####` is the CORRECT, expected registered-mask output — not evidence of a scalar-fallback mismatch. Confirmed definitively via a live `ramboq_api` error-log grep showing it currently emits the identical `ZG####`/`ZJ####`/`D1####` masks. `mask_account()`'s own top-of-function docstring example (`'ZG0790' → 'Z1####'`) is itself stale relative to `register_accounts()`'s real, current implementation and should be corrected in a future pass — not done here (out of scope, docstring-only, no behavioural effect).
- **Confirmed coverage limit — `daily_book` itself doesn't go back as far as the tradebook (verified against prod, 2026-12-03, not assumed).** `MIN(daily_book.date WHERE kind='positions')` = 2026-05-08; `MIN(broker_pnl_history.trade_date WHERE report_type='tradebook' AND instrument_type IN ('option','future'))` = 2026-04-01. Since this mechanism detects transitions purely from day-over-day `daily_book` diffing, it structurally CANNOT recover any transition that occurred (and fully closed) before 2026-05-08 — regardless of how rich the tradebook history is. Of the "683 of 1,860" pre-AlgoOrder trades, only the slice falling on or after 2026-05-08 is recoverable by this job; the ~5-week slice before that is a confirmed, permanent gap for this mechanism (a different mechanism, keyed off the tradebook alone with no `daily_book` cross-check, would be needed to close it — not attempted here, out of scope for this change). `_resolve_effective_start_date()` (reused from `payoff_clip.py`, read and confirmed — not assumed — to be a real `MIN(daily_book.date)` query, never a recent-window default) is exactly this boundary.
- **MCX winter-session "D+1" hypothesis — checked against real data, REFUTED.** A concern was raised that a winter MCX settlement snapshot (captured around 00:10-00:15 IST the next calendar day, since the EOD batch runs shortly after the 23:55 winter close) might get dated to the WRONG calendar day in `daily_book.date`, breaking the exact-day tradebook lookup. Checked directly: a real row captured at `2026-11-30 18:41:29 UTC` (= `2026-12-01 00:11 IST`) is stored with `daily_book.date = 2026-11-30` — the TRADING SESSION's own date, not the wall-clock calendar date of capture. Confirmed correct; no fix needed.
- **Open residual, confirmed via real data, NOT fixed — a position closed by a real trade with no trailing `daily_book` zero-row can get attributed to the WRONG day.** Verified against prod: `GOLD26NOV125000PE` (ZG0790) has real `daily_book` rows through 2026-11-22, then NONE for 2026-11-23 through 2026-11-29 (a genuine snapshot gap, not a flat week — the position unambiguously existed on 11-22). This is the SAME documented behavior CLAUDE.md's own "Expiry-day position freeze" entry already describes ("a symbol's `daily_book` rows can simply STOP appearing... once its contract has expired... no trailing qty=0 row") — a PRE-EXISTING characteristic of `daily_book`'s own snapshot writer, not something this job introduces. Because `reconstruct_position_timeline()`'s own `_expire_past_dated_legs()` only force-flattens a leg once the loop reaches a day `>=` that contract's real parsed expiry, a position that was REALLY closed by a trade on, say, 11-23 (several days before its own November expiry) produces NO transition frame until the loop reaches the expiry date itself — and that frame's `as_of` is the EXPIRY date, not the 11-23 trade date. This job's own `_tr_fetch_symbol_trades(..., trade_date=as_of)` then looks for a trade on the EXPIRY date, finds none (the real trade was on 11-23), and correctly, safely bumps `skipped_no_trade` — **never a wrong row, only a missed one**, the same "never guess, skip when uncertain" direction every other skip in this module already takes. Deliberately NOT fixed this round: this limitation is INHERITED from `reconstruct_position_timeline()`/`payoff_clip.py`'s own transition-identity rule (the frame's `as_of` IS the transition's identity for BOTH consumers, by the operator's own explicit "reuse wholesale" instruction) — widening this job's OWN trade lookup to a date RANGE instead of an exact match would make its `(account, symbol, session_date)` attribution diverge from what `payoff_clip.py`'s own frame `as_of` already represents for the SAME transition, reintroducing exactly the two-independent-implementations risk the reuse mandate exists to prevent. Fixing it properly belongs at the `payoff_clip.py`/`reconstruct_position_timeline()` level (so both consumers benefit symmetrically), which is a separate, bigger decision for the operator, not attempted here.
- **Historical underlying-spot resolution — investigated, not assumed, then deliberately NOT given an EOD-close fallback.** A future leg's own traded price IS its underlying reference (same convention as the live path, no fetch). An option leg needs the underlying's HISTORICAL price at the triggering trade's own timestamp, via `intraday_store.get_or_fetch_intraday()`. Investigated what that function does on a cold/too-old request: Tier 3 (`broker.historical_data()`) resolves its instrument token from `_get_today_token_map()` — TODAY's live instrument list — so an anchor future that has itself since expired/rolled (the dominant case for a months-old backfill candidate) has no token there and Tier 3 returns `[]` (a definitive miss, not an exception), with no distinction from "the date is outside Kite's own lookback window" (both converge to the same empty result). Given that, this module does NOT add a coarser `ohlcv_daily`-EOD-close fallback (the kind `positions.py:_model_fetch_unheld_anchor_baseline()` uses for a DIFFERENT, prior-session-close question) — a daily CLOSE price stands in for a specific INTRADAY moment only approximately, and both downstream consumers' own contracts (`positions.py`'s σ-calibration baseline, `payoff_clip.py`'s "the real underlying price at fill time" chart marker) depend on genuine intraday precision; silently substituting a less-precise EOD number would violate that contract rather than honestly degrading it. On a definitive empty/too-old result this module leaves `underlying_exchange`/`underlying_symbol`/`underlying_price` all `None` — the SAME all-or-nothing degrade the live path's `_cb_resolve_option_underlying()` already uses on failure — and still inserts the row with its order-shape fields intact, never retried again once inserted. The resolved spot is the nearest 30-minute bar's own CLOSE to the trigger timestamp, so real precision is roughly ±30 minutes, not exact-to-the-second; and the row's `fill_price` is the LAST contributing trade's own price (never a volume-weighted average across the transition's trades), consistent with using that same trade's timestamp as the capture moment.
- **Runs IN-PROCESS, never a subprocess** — unlike `scripts/kite_console_pnl_sync.py`'s Playwright-driven steps (kept out of `ramboq_api` for the OOM/blocking reasons at `_daily_pnl_sync_cycle`'s own module comment), this only makes plain broker REST calls (`get_or_fetch_intraday()`), the same kind of in-process broker call this backend already makes from dozens of routes/background tasks. Hooked into `_daily_pnl_sync_cycle()` (`background.py`) AFTER the Kite tradebook sync subprocess step (so the `broker_pnl_history` rows it needs already exist) and BEFORE the Dhan steps (so a slow/failing run never blocks Dhan's own sync); same prod-only gate, own try/except so a crash never blocks the Dhan steps either.
- **Live postback-triggered capture path is unchanged** — a live fill is typically the sole trade causing its own transition anyway, `trade_id` stays `NULL` on every live-path row, and this change touches `entry_baseline.py` not at all.
- **Known residual, not fixed:** a day with BOTH a platform-tracked fill and a manual outside-platform fill on the same (account, symbol) shows only the live-path row(s) for that day — the existing-row check is all-or-nothing per `(account, symbol, session_date)`, so the manual fill's own contribution to that day's transition is not separately captured. Narrow in practice (same account+symbol+day collision of a tracked AND an untracked trade).
- Tests: `backend/tests/test_entry_baseline_reconcile.py` (schema: null `algo_order_id` + non-null `trade_id` accepted, `reconcile_key` conflict is a no-op, multiple NULL `reconcile_key`s coexist; per-transition unit: zero-delta/already-existing/no-trade/unregistered-account/session-mismatch skips, futures-own-price with no fetch, option historical-spot resolution via a mocked `get_or_fetch_intraday` incl. a real naive-IST `order_execution_time` format and a late-MCX-evening trade confirmed against a live prod row, the empty-bars degrade-to-null-spot case, the RAISED-exception defer-not-degrade case, BUY/SELL delta-sign resolution; Kite-only scope; cursor read/write round-trip + malformed-value handling + already-caught-up skip; the stall/starvation fix, both rounds (budget-exhaustion mid-window still advances past completed frames; a two-root multi-run scenario confirming neither root starves the other; a FULLY-completed quiet window reaching the window's own end so a root that opens/closes then stays flat for over 25 days still reaches a genuinely new transition ~40 days later); `FrameCapExceeded` handling; the missing-marker-skips-the-run and marker-caps-the-upper-bound cases; the marker-read-bypasses-a-stale-`get_string`-cache case; three environmental-conditions-defer cases (existing-row check raising, tradebook lookup raising, unregistered account); three broker-health-probe cases (probe-confirms-unhealthy defers, probe-confirms-healthy proceeds with the null-spot insert, probe memoized once per exchange); two end-to-end runs confirming a real missing transition is reconciled once and a second run never duplicates it).
- Invariant: this reconciliation job never writes more than one `fo_entry_baselines` row per real position-change transition, keyed by the transition's own `(account, symbol, session_date)` identity — never by a raw trade/fill. A transition with no corroborating tradebook trade is left unreconciled, permanently and correctly, rather than guessed at. A historical spot that cannot be resolved to genuine intraday precision is left `None`, never silently downgraded to a coarser number presented as the real fill-time price. A transient broker failure — confirmed via a live probe, never a bare exception-check alone — is never baked in as a permanent null-spot row. A genuinely environmental condition (a DB query raising, momentary registration unavailability) defers rather than permanently skips. A per-run budget never lets one root's backlog starve every other root forever — the cursor always advances past whatever was genuinely, safely completed, and a fully-quiet window still reaches its own end. This job never looks past a day its own tradebook sync hasn't confirmed complete, read fresh from the DB, never a stale in-process cache.

Full incident history: CLAUDE_HISTORY.md.

---

**Kite Console MTD marker stalled since 2026-12-03 — fresh browser page per report group, and `pnl`
gets the staggered CSV wait (2026-12-09; uncommitted on `workshop`)** — Two independent root causes,
both seen in prod logs, each preventing `task_markers.kite_console_pnl_sync_last_mtd_end_date` from
advancing.
- **Root cause A — resource pressure from one long-lived page.** `navigate_to_reports()`
  ([kite_console_pnl_sync.py:750](../../scripts/kite_console_pnl_sync.py#L750)) reused one page across an
  account's whole run. Tradebook now scrapes every weekday, and the accumulated pressure made tradebook
  scrapes fail chronically (7 of 7 days in prod logs). Fix: `KiteConsoleReportsPage.refresh_page(context)`
  ([:480](../../scripts/kite_console_pnl_sync.py#L480)) closes the page and opens a new one via
  `context.new_page()`, in the same context (same session, never a new context), then re-verifies login.
  If re-auth fails it reverts to the old, proven-authenticated page rather than proceeding unverified.
  It is wired once per `(segment, report_type)` group in `_scrape_segment_chunks()`
  ([:2964](../../scripts/kite_console_pnl_sync.py#L2964), call at [:2986](../../scripts/kite_console_pnl_sync.py#L2986)),
  and once before the ledger loop in `_scrape_ledger_chunks()`
  ([:3032](../../scripts/kite_console_pnl_sync.py#L3032), call at [:3065](../../scripts/kite_console_pnl_sync.py#L3065)).
  The context is threaded through `_console_login_and_scrape_sync()`
  ([:2507](../../scripts/kite_console_pnl_sync.py#L2507)).
- **Failure telemetry split.** `navigate_to_reports()` now classifies its failures. A plain navigation
  timeout logs `kind=nav_timeout` at WARNING ([:815](../../scripts/kite_console_pnl_sync.py#L815)), the common
  case. A genuine Kite-side 5xx logs `kind=upstream_5xx` at ERROR ([:794](../../scripts/kite_console_pnl_sync.py#L794))
  and raises the new `ConsoleUpstreamError` ([:356](../../scripts/kite_console_pnl_sync.py#L356)), a subclass of
  `ConsoleStructuralError` ([:346](../../scripts/kite_console_pnl_sync.py#L346)). A 5xx now fails fast on
  attempt 1 rather than retrying into the same resource pressure.
- **Honest scope of the 5xx telemetry.** No confirmed historical 503 exists. The ZJ ledger incident of
  2026-12-08, first attributed to a 503, is a plain navigation timeout in the real logs. The
  `upstream_5xx` line is forward-looking only and does not explain the 12-08 incident.
- **Root cause B — the staggered CSV wait excluded `pnl`.** The 2026-12-04 staggered wait in
  `trigger_download()` (`_CSV_EXPORT_STALENESS_WAIT_BASE_S` / `_CAP_S`, 5 s / 20 s,
  [:2632-2633](../../scripts/kite_console_pnl_sync.py#L2632)) covered tradebook and ledger only. The same
  stale-export race therefore recurred daily for commodities-pnl, confirmed 5-6 days behind for both live
  accounts. Fix: the `applies_staggered_wait` gate ([:1133](../../scripts/kite_console_pnl_sync.py#L1133)) now
  includes `pnl`. The separate `is_empty_checkable` gate is unchanged. `pnl` still has no
  `#date_fetched_label` corroboration for its own confirmed-empty short-circuit.
- Degradation is unchanged. A failure still degrades one chunk only and never aborts the account's run.
- Invariant: one report group's resource pressure never blocks the MTD marker for the whole run. Each
  group starts on a fresh page, and a genuine upstream failure is classified rather than retried into the
  same trap.
- Not provable in CI. This is real Playwright against the real Kite Console, run standalone. Watch the
  next real 05:30 IST run. The MTD marker should advance (first time since 2026-12-03), commodities-pnl
  staleness should close, and `kind=nav_timeout` lines should dominate with `upstream_5xx` near zero.
- Tests: `backend/tests/test_kite_console_pnl_sync.py`. The staggered wait applies to `pnl` identically to
  tradebook and ledger. `navigate_to_reports()` and `_console_login_and_scrape_sync()` request a genuinely
  fresh page per group rather than reusing one object across the run.

**Kite Console sync gets a bounded same-day retry; a considered NAV re-trigger was dropped (2026-12-11)** —
Before this, a failed daily Kite Console sync (the chronic 00:01-00:40 UTC / 05:31-06:10 IST navigation-
timeout pattern documented above — strongly suspected Kite-side Console degradation during that narrow
window, confirmed via a clean mid-day manual run and a 15-navigation stress test both succeeding instantly
with server CPU idle ~90%+, though not yet proven since the deployed fix above hasn't been exercised by a
real failing night yet) had no same-day recovery — a failure meant waiting until tomorrow's 05:30 IST run.
- **Retry.** `_PNL_SYNC_KITE_MAX_ATTEMPTS = 5` (total attempts, including the first try — not 5 retries on
  top of it) and `_PNL_SYNC_KITE_RETRY_INTERVAL_S = 30 * 60`
  ([background.py:1204-1216](../../backend/api/background.py#L1204)). `_run_pnl_sync_step()` now returns `bool`
  (`True`/`False` for success/failure) instead of `None` — no other caller inspected the prior return value.
  `_daily_pnl_sync_cycle()` restructured: Kite attempt 1 → `entry_baseline_reconcile` → both Dhan steps →
  (only if Kite attempt 1 failed) a retry loop, sleeping 30 min between attempts, up to 5 total, with a
  same-IST-calendar-day cutoff (`timestamp_indian().date()` compared against the date captured at cycle
  start — not a fixed hour, since this job's own window spans past UTC midnight). On eventual retry
  success, `entry_baseline_reconcile` runs a SECOND time (idempotent, marker-gated) to pick up what the
  retry just unblocked.
- **Dhan is never delayed behind a Kite retry.** The retry loop runs LAST, after Dhan's two steps have
  already completed — preserving this cycle's pre-existing "one step's failure never blocks the next"
  invariant. A worst-case 5-attempt sequence (up to ~2.5h of sleeps plus up to 2700s × 5 of step timeouts)
  finishes many hours before tomorrow's 05:30 IST spawn; `_spawn_daily_pnl_sync()`'s existing
  `_PNL_SYNC_TASK.done()` double-spawn guard needed no change.
- **A NAV re-trigger was proposed, investigated, and deliberately dropped.** The operator also asked that
  "the performance historical P&L" be updated after a successful refresh. Investigation found: (1) the
  PerformancePage "Historical Performance" grid (`fetchHistoryPnlByAccountMonth` →
  `get_pnl_by_account_month()`, [history.py](../../backend/api/routes/history.py)) is a plain live DB query with
  NO caching anywhere in the stack — already always fresh the instant `broker_pnl_history` rows land,
  nothing to trigger; (2) `_task_nav_compute` (background.py:3492), the 16:00 IST NAV writer initially
  assumed to need a nudge, is **dead code — never scheduled**; the real nightly NAV writer is
  `_run_nav_compute_once` via `_task_post_market_cron`, firing at ~23:45 IST (MCX close + 15 min), hours
  after even a worst-case 5-attempt Kite retry sequence finishes, and it already does its own idempotent
  overwrite with real EOD data regardless of the morning's outcome; (3) calling `write_nav_snapshot()`
  mid-morning after a retry succeeds would have a real edge-case regression risk — if that evening's own
  snapshot comes back understated and a row already exists for `target` (our mid-morning write), the
  forced-write guard ([nav.py](../../backend/api/algo/nav.py), "never regresses an already-good row") would skip
  the evening write entirely, permanently leaving an unlabeled partial-day number as that day's final
  record — worse than today, where a missing row at least falls through to a clearly `"UNDERSTATED"/
  "FORCED"`-labeled fallback. Operator confirmed: drop it. No `write_nav_snapshot` call exists anywhere in
  `_daily_pnl_sync_cycle()` — pinned by a source-level test so a future edit doesn't silently re-add this
  risk.
- Invariant: a Kite Console sync failure gets up to 5 same-day attempts, 30 minutes apart, never crossing
  an IST calendar-day boundary. Dhan's sync and `entry_baseline_reconcile`'s first pass are never delayed
  waiting on a Kite retry. A `nav_daily` row is never written by this cycle at all — that stays the
  exclusive job of the regular ~23:45 IST compute.
- Tests: `backend/tests/test_daily_pnl_sync.py` (16 tests — `TestRunPnlSyncStep`'s 5 extended for the new
  bool return; `TestDailyPnlSyncCycle`'s success/retry-success/exhaustion/date-rollover cases;
  `TestSourceWiring`'s ordered-Dhan-list and no-`write_nav_snapshot` pins).


**`entry_baseline_reconcile.py` budget starvation fixed with true round-robin; tradebook month-coverage gap check; Dhan empty-response diagnostics (2026-12-14; commit `ab1fdf47f`)** —
A fixed-order per-root loop let one root's unmatchable backlog consume the whole per-run budget.
- **Starvation, confirmed live.** `run_entry_baseline_reconciliation()` iterated roots in one sorted
  order and gave the first root the entire run's budget. A root stuck on `skipped_no_trade` (a permanent
  tradebook gap, not a transient failure) spent every run's budget, so every later-sorting root was
  starved on every run. Live: `task_markers.entry_baseline_reconcile_cursor_CRUDEOIL` stuck for weeks
  while 11 of the 14 F&O roots never got a cursor at all.
- **Fix.** `_tr_run_root_one_pass()` ([entry_baseline_reconcile.py:876](../../backend/api/algo/entry_baseline_reconcile.py#L876))
  runs one root for one pass on a LOCAL budget slice. `_tr_run_round_robin()`
  ([:940](../../backend/api/algo/entry_baseline_reconcile.py#L940)) cycles the pending roots, each taking a floor
  share of the REMAINING global budget (`max(1, budget // len(pending))`), recomputed every pass. A root
  leaves rotation for the rest of the run when it is caught up through yesterday, or when its pass ended
  for a non-budget reason (a hard window failure or an environmental defer), and it gets a fresh attempt
  next run. Per-window and per-frame logic is unchanged. The entry point is at
  [:1068-1074](../../backend/api/algo/entry_baseline_reconcile.py#L1068).
- **Month-coverage gap check (new).** `_check_tradebook_month_coverage_gap()`
  ([background.py:1466](../../backend/api/background.py#L1466)) compares, per active Kite account and F&O bucket
  (NFO/BFO/CDS/BCD against MCX/NCO), the calendar months where `daily_book` shows a real F&O quantity
  change with the months `broker_pnl_history` holds any tradebook row. It was added after a confirmed
  silent three-month hole in Kite's commodities tradebook (Jun, Jul and Aug 2026, both live accounts)
  that nothing in the pipeline detected; it was found only by a manual DB audit. The check alerts through
  `_pnl_gap_emit_alerts()` and does NOT backfill. It re-fires daily until the operator runs
  `scripts/kite_console_pnl_sync.py --mode backfill`. The upper bound comes from the MTD "synced through"
  marker, read by direct settings SELECT; a missing marker skips the whole check.
- **Dhan diagnostics (no behaviour change).** `scripts/dhan_pnl_sync.py` logs the raw
  `trade_history()` shape for every chunk attempt, not only non-empty ones: `result_shape="empty"` at
  INFO, `result_shape="raised"` at WARNING, plus `type(broker).__name__`
  ([dhan_pnl_sync.py:518-531](../../scripts/dhan_pnl_sync.py#L518); code comments cite this as "Fix 5"). Before
  this, Dhan's marker advanced daily for months while zero trade or ledger rows were ever ingested, and the
  logs could not show whether the account was idle or the call was swallowed.
- Invariant: one budget never lets one root's unmatchable backlog starve every other root across runs. A
  root stuck on a permanent tradebook gap yields its turn on every pass. A missing-month hole in the Kite
  tradebook is reported automatically, never silently. A Dhan empty result is distinguishable from a
  swallowed one in the logs.
- Tests: `backend/tests/test_entry_baseline_reconcile.py` (`TestRoundRobinStarvationFix`),
  `backend/tests/test_daily_pnl_sync.py` (`TestCheckTradebookMonthCoverageGap`),
  `backend/tests/test_dhan_pnl_sync.py` (`TestSyncAccountTrades`).

**Kite Console `pnl` confirmed-empty marker collided on dedup key; equity overwrote derivatives (2026-12-14; commit `ab1fdf47f`)** —
- **Confirmed live.** ZG0790 and ZJ6294 each had an equity and a derivatives confirmed-empty marker for
  2026-12-01 to 2026-12-11. Both collapsed onto ONE `broker_pnl_history` row, and derivatives'
  `/realize-pnl` coverage stuck at a stale date.
- **Root cause.** The `pnl` branch of `build_dedup_key()` ([pnl_history.py:191-192](../../backend/api/algo/pnl_history.py#L191))
  is `symbol:expiry:pull_start:pull_end`, with no segment. A real pnl row is safe, because its tradingsymbol
  already differs by segment. The synthesized confirmed-empty row uses the fixed sentinel symbol
  `__NO_ACTIVITY__` and carries no expiry, so both segments produced the identical key. `ingest_rows()`
  upserts on `(account, report_type, dedup_key)`, so the second `ON CONFLICT DO UPDATE` overwrote the first.
- **Fix, scoped to the synthesized row.** The segment is carried inside that row's own `expiry` field, the
  only other input to the `pnl` branch
  ([kite_console_pnl_sync.py:3469-3500](../../scripts/kite_console_pnl_sync.py#L3469)). The shared
  `build_dedup_key()` is deliberately NOT changed: doing so would re-key every already-synced real pnl row on
  its next re-sync and insert duplicates. The persisted `expiry` column is derived from `symbol`, so it is
  unaffected.
- Invariant: a synthesized confirmed-empty marker's dedup key includes its segment, so an equity and a
  derivatives marker for the same account and range never share a row. The shared pnl dedup formula must
  not change without a migration plan, because it re-keys every stored pnl row.
- Tests: `backend/tests/test_kite_console_pnl_sync.py` (`TestConfirmedEmptyPnlDedupKeySegmentFix`).


**Incremental refresh audit (2026-12-16) — P&L / tradebook / ledger, Kite Console and Dhan** —
Audited against prod (`ssh ramboq`, SELECT only, masked accounts): markers, `.log` files,
`broker_pnl_history`, `daily_book`. Evidence: the Kite MTD marker advanced daily after 2026-12-11
(2026-12-15 on the morning of 12-16); tradebook/ledger refresh daily for both Kite accounts; dedup holds
(zero duplicate `(account, report_type, dedup_key)` and zero duplicate Kite `trade_id`); Dhan runs clean
daily but ingests 0 rows because both Dhan accounts have had no trades or positions since 2026-06-26
(`daily_book`), so "0 rows" is a genuinely idle account, not a swallowed call. Open data holes, operator
action required: ZG tradebook commodities Jun/Jul/Aug, ZG derivatives Jun/Jul, ZJ commodities Jun/Jul/Aug
(the daily `[PNL-GAP-CHECK]` CRITICAL names them). Also unchanged: equity/derivatives `pnl` scrapes fail
("download never fired") every day on both accounts and are masked by the confirmed-empty fallback,
costing about 12 minutes per run; not changed because the empty-state selector is unverified.
- **MTD month-boundary hole (latent, fixed).** `build_mtd_plan()` always started at `end`'s month
  start. A marker left in an earlier month (every attempt failed across a month turn, e.g. marker Nov 27,
  `end` Dec 1) pulled only Dec 1 and the success then certified Nov 28-30 as synced; equity has no expiry
  plan to backstop it, and `entry_baseline_reconcile` would mark those days `skipped_no_trade`
  permanently. It now re-anchors to the marker's month, clipped to `_SYNC_RANGE_LOOKBACK_DAYS` with a
  WARNING.
- **Narrowed runs advanced the global markers (fixed).** `--account`/`--segment`/`--ledger-only` (and the
  new `--since`) on the Kite script, and `--account` or a gap-leaving `--start` on the Dhan script, advanced
  the markers and reconciliation as if the whole run had completed. `_run_is_partial()` (Kite) and
  `_dhan_marker_may_advance()` (Dhan, also never regresses) gate this.
- **`--since YYYY-MM-DD` (backfill only).** Heals a known hole without re-pulling from 2026-04-01. The
  gap-check alert now prints the exact command. After healing, delete the matching
  `task_markers.entry_baseline_reconcile_cursor_<ROOT>` rows (or set them to the hole start): the cursor
  has already passed the hole months and their transitions were counted `skipped_no_trade` permanently.
- **Empty ledger pull deleted stored rows (fixed).** `ingest_ledger_rows()` is delete-then-insert per
  month; a zero-row parse (a blank render, or a swallowed-empty Dhan response) wiped the month. It now
  keeps existing rows and warns. A real flat Kite month still carries the Opening/Closing sentinel rows,
  so the replace contract is unchanged.
- **Concurrent runs (fixed).** The Console scraper takes a non-blocking `flock`
  (`/tmp/ramboq_kite_console_sync.lock`); a second instance exits 75 so the cycle's retry loop treats it
  as a failure. The step-timeout kill now also reaps the child.
- **Restart mid-retry (fixed).** The same-day retry lives in one in-memory task; a deploy while it
  slept lost every remaining attempt (the 05:30 marker was already done). The cycle now writes
  `task_markers.pnl_sync_cycle_done_date` on every normal exit (never on cancel); a boot that finds the
  05:30 wake-up done but this marker behind re-spawns the cycle (`_pnl_sync_needs_resume`). An absent
  marker never resumes.
- **No alert on a multi-day stall (fixed).** The 2026-12-03 to 12-11 marker stall produced only per-run
  CRITICALs. `_check_pnl_sync_staleness()` runs at the end of every cycle and raises one
  `pnl_sync_stale` CRITICAL when the MTD marker trails the last completed session by 3+ weekdays.
- Invariant: a narrowed or gap-leaving run never advances a "synced through" marker; an empty pull never
  deletes stored ledger rows; the MTD range always covers the marker's own month tail; a cycle interrupted
  by a restart is resumed, and a multi-day stall always raises its own alert.
- Tests: `backend/tests/test_pnl_sync_incremental_audit_2026_12_16.py`.

**Background task package layout (2026-12-17)** — The former single-file `backend/api/background.py` task bodies live in [`backend/api/background_tasks/`](../../backend/api/background_tasks/), one module per task family. The P&L sync tasks are in [`pnl_sync.py`](../../backend/api/background_tasks/pnl_sync.py). Other families include `lifecycle.py`, `market_status.py`, `session_cycle.py`, `perf_refresh.py`, `broker_fetch.py`, `order_tasks.py` and `retention.py`. `background.py` is a facade. It re-exports every name, owns `_supervised`, `on_startup` and `on_shutdown`, and forwards `mock.patch` and attribute writes to the owning module.
- Invariant: rebindable module state (for example `_MARKET_STATUS_CACHE`, `_DAILY_CONTENT_TASK`) is read and written only in its owning module, so a patch on the facade reaches the function body that looks the name up. Tests: `test_background_surface.py`, `test_background_startup_registry.py`, `test_background_helpers.py`. Long loops in the split package have no behavioural tests yet (open in the backlog).

## Hard rules (summary, moved from CLAUDE.md 2026-12-26)

Read these before touching this area; the sections below hold the full mechanism and tests.

- *Kite Console P&L, tradebook and ledger backfill*: a Console scrape never changes the live trading account's login state. The masked account is the only account identity written to disk, to logs, or into an alert.
- *A stale CSV export from the immediately-preceding chunk bloc*: a tradebook chunk's stale-content detection must distinguish a genuine small-minority carried-forward prefix (filter, never fatal) from a majority/all-stale download (raise loud, never …
- *A pnl-only segment failure (Playwright navigation timeout on*: the MTD marker (`task_markers.kite_console_pnl_sync_last_mtd_end_date`) advances whenever every account's tradebook+ledger data for this run came in clean, independent of whether an …
- *Kite Console sync failure alerts (#109)*: any P&L, tradebook or ledger failure alerts with the report named and the masked account (scrape, validation and ingest/DB errors per chunk, login failed, crashed). A login cool-off skip alerts once per account per cool-off episode (`kite_console_sync_skipped`, marker keyed by the persisted `blocked_until`), and one end-of-run `kite_console_sync_summary` lists per account which reports failed and why; it is sent only when something failed and never on a narrowed or dry run. Logic lives in `scripts/kite_console_sync_alerts.py`.
- *Dhan historical trade and ledger backfill*: a Dhan backfill never opens a second session against the live Dhan token. Its rows carry `broker='dhan'` in the shared table.
- *Daily MTD (month-to-date) refresh*: on any given morning, a segment due for both the expiry trigger and the MTD trigger gets exactly one merged plan entry and one Console login. Each marker advances only when its own trigger …
- *History API and MCP tools*: the GET routes never write. Every row a route returns is already in an audited table.
- *`fo_entry_baselines`*: a captured row's order-shape fields (side/quantity/fill price) are available whenever `mode == "live"` and the fill is a real F&O trade, regardless of whether the underlying spot ever …
- *`entry_baseline_reconcile.py`*: this reconciliation job never writes more than one `fo_entry_baselines` row per real position-change transition, keyed by the transition's own `(account, symbol, session_date)` identity — …
- *Kite Console MTD marker stalled since 2026-12-03*: one report group's resource pressure never blocks the MTD marker for the whole run. Each group starts on a fresh page, and a genuine upstream failure is classified rather than retried into …
- *Kite Console sync gets a bounded same-day retry; a considere*: a Kite Console sync failure gets up to 5 same-day attempts, 30 minutes apart, never crossing an IST calendar-day boundary. Dhan's sync and `entry_baseline_reconcile`'s first pass are never …
- *`entry_baseline_reconcile.py` budget starvation fixed with t*: one budget never lets one root's unmatchable backlog starve every other root across runs. A root stuck on a permanent tradebook gap yields its turn on every pass. A missing-month hole in …
- *Kite Console `pnl` confirmed-empty marker collided on dedup*: a synthesized confirmed-empty marker's dedup key includes its segment, so an equity and a derivatives marker for the same account and range never share a row. The shared pnl dedup formula …

## Session-roll gate (2026-12-20)

The daily Kite/Dhan sync no longer starts at the 05:30 wake-up unconditionally. `run_after_session_roll()` (`backend/api/background_tasks/pnl_sync_guard.py`) holds the cycle until the 08:00 IST new-session transition has run, read from the existing `task_markers.prev_close_fix_date` marker (`_pcf_marker_date() == today`), never earlier than 08:00. Reason: before the roll, positions Day P&L still carries the previous session's realized profit, and importing the same profit into `broker_pnl_history` (NAV realized) counted it twice.

- Non-trading days (`is_trading_day_today`) skip the gate: positions are frozen, nothing double counts.
- Restart at 06:00 spawns the waiter (it polls every 60 s); the cycle itself does not run until the marker lands. The cycle-done-marker skip and the 22:00 resume deadline are unchanged.
- Known gap: on a trading day whose marker never lands (snapshot task down), the sync is released at 12:00 IST with a CRITICAL log, accepting a possible temporary overlap over a deadlock. A marker read error fails open.
- Retries inside the cycle (30 min apart) happen after the gate, so they inherit it; a retry never crosses the IST day.
- Tests: `test_pnl_sync_session_roll_gate.py`.

## Known gap: Groww has no P&L / tradebook / ledger sync (#109, 2026-12-26)

Only `scripts/kite_console_pnl_sync.py` and the Dhan sync write `broker_pnl_history`; there is no Groww equivalent. Groww fills reach `trade_fills` through the order-book derived path only (`quality`/`source` mark them derived), and Groww realized P&L is not backfilled into NAV realized. No safe sync exists today: Groww exposes no tradebook or ledger endpoint with a stable `trade_id` the way the Kite Console does, so a guessed key would break the `(broker, account_key, trade_id)` idempotency. Revisit if Groww publishes one. Until then a Groww fill gap is not repaired by the daily reconcile.

## Same-evening fills check (#109)

`trade_fill_evening_check.alert_fill_drift` runs on each settled close (from `_snapshot_close`): read-only compare of the `daily_book` trades snapshot (broker `trades()` rows, with `trade_id`) against `trade_fills` for the session; one alert per session date, masked accounts, never writes fills. The next-morning Console reconcile still does the repair. Rows without a `trade_id` are skipped.
