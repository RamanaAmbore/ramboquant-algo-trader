# News accumulation and Gemini Market Outlook

Moved verbatim from CLAUDE.md on 2026-12-15 (see CLAUDE.md "Reference index"). Read when working on this area.

**News accumulates and never truncates; tighter dedup; 2-year retention; Gemini Market Outlook tab (2026-12-04)** —
`news_headlines` is topped up daily, never wiped. The 05:30 IST cycle no longer truncates, and the table is
purged only by age.
- **Accumulate, not reset.** `_perform_news_daily_refresh_once()` ([news.py:649](../../backend/api/routes/news.py#L649))
  replaced the old `_perform_news_reset_once`. It runs the same `_accumulate_fresh_into_db()`
  ([news.py:596](../../backend/api/routes/news.py#L596)) purge-then-insert core as the live `_fetch_and_accumulate()`
  ([news.py:607](../../backend/api/routes/news.py#L607)). There is no `DELETE`. Thin wrapper:
  `_perform_news_refresh_once()` ([background.py:1371](../../backend/api/background.py#L1371)).
- **Dedup.** `_title_fingerprint()` ([news.py:183](../../backend/api/routes/news.py#L183)) uses the FULL informative
  token set from `_title_tokens()` ([news.py:166](../../backend/api/routes/news.py#L166)); the old `[:10]`
  alphabetical slice is gone. A second check, `_is_near_duplicate()` ([news.py:205](../../backend/api/routes/news.py#L205)),
  applies Jaccard `|A∩B|/|A∪B|` at `_JACCARD_DUP_THRESHOLD = 0.75` ([news.py:162](../../backend/api/routes/news.py#L162)).
  Jaccard runs only in `_insert_new_headlines()` ([news.py:469](../../backend/api/routes/news.py#L469)), against
  new items plus the window's surviving token sets. It is never pairwise across the table.
- **Dedup window.** `_DEDUP_WINDOW_DAYS = 30` ([news.py:160](../../backend/api/routes/news.py#L160)) scopes
  `_purge_stale_db_rows()` ([news.py:413](../../backend/api/routes/news.py#L413)). Rows older than the window are never
  touched by dedup. This is a performance bound only.
- **Display window with a staleness fallback.** `_DISPLAY_WINDOW_DAYS = 7` ([news.py:161](../../backend/api/routes/news.py#L161))
  caps the two display reads, `_build_news_response_from_db()` ([news.py:578](../../backend/api/routes/news.py#L578))
  and `_fetch_and_accumulate()`'s final read. Both go through `_query_display_rows()` ([news.py:548](../../backend/api/routes/news.py#L548)).
  If the 7-day window is empty, it falls back to the latest `_DISPLAY_FALLBACK_LIMIT = 100` rows
  ([news.py:545](../../backend/api/routes/news.py#L545)) and marks the response `stale=True, source="snapshot-fallback"`.
  This keeps a dead RSS feed or an un-migrated dev table from showing blank.
- **2-year retention, once per IST year.** `_perform_news_retention_purge_once()` ([news.py:774](../../backend/api/routes/news.py#L774))
  deletes rows older than `_NEWS_RETENTION_YEARS = 2` ([news.py:163](../../backend/api/routes/news.py#L163)). It runs only
  when `_news_retention_purge_needed()` ([news.py:717](../../backend/api/routes/news.py#L717)) sees a stored year
  (`news.last_retention_purge_year`, [news.py:714](../../backend/api/routes/news.py#L714)) that differs from the
  current IST year. The marker is read with a direct settings-table SELECT, never the cached `get_string()`.
  The check is year-comparison, so it is catch-up-safe after downtime.
- **Index.** `ix_news_headlines_published_at` already exists ([database.py:701](../../backend/api/database.py#L701)).
  No new index was added. `NewsHeadline.published_at` is at [models.py:1834](../../backend/api/models.py#L1834).
- **Market Outlook table and generation.** `MarketOutlook` ([models.py:1675](../../backend/api/models.py#L1675)) has the
  same id=1 upsert shape as `MarketReport` ([models.py:1662](../../backend/api/models.py#L1662)).
  `get_market_outlook()` ([genai_api.py:248](../../backend/shared/helpers/genai_api.py#L248)) mirrors
  `get_market_update()` ([genai_api.py:173](../../backend/shared/helpers/genai_api.py#L173)). It reuses
  `_get_portfolio_details()` for holdings and positions, and takes that day's `MarketReport` content plus the
  7-day headlines. It returns `None` on any failure, and it never gives a numeric price forecast. Shared
  markdown cleanup is `_clean_genai_markdown()` ([genai_api.py:153](../../backend/shared/helpers/genai_api.py#L153)).
- **Cycle wiring.** `_daily_content_refresh_cycle()` ([background.py:1553](../../backend/api/background.py#L1553))
  runs market, then news, then outlook (`_attempt_outlook_refresh_if_ready()`, [background.py:1540](../../backend/api/background.py#L1540)),
  then the retention purge ([background.py:1589](../../backend/api/background.py#L1589)). The outlook step attempts
  generation only after BOTH market and news succeed that day. `_outlook_needs_refresh_today()`
  ([background.py:1381](../../backend/api/background.py#L1381)) and `_perform_outlook_refresh_once()`
  ([background.py:1488](../../backend/api/background.py#L1488)) mirror the market pair. The retry loop hard-stops at 08:00 IST.
- **Serving.** `GET /api/market/outlook` is `MarketController.get_market_outlook` ([market.py:314](../../backend/api/routes/market.py#L314)).
  Prod reads the row through `_db_only_outlook()` ([market.py:150](../../backend/api/routes/market.py#L150)),
  which has no Gemini fallback. Dev proxies prod over loopback via `_dev_outlook_content()`
  ([market.py:188](../../backend/api/routes/market.py#L188)) and `fetch_from_prod()`.
- **Prompt keys.** `genai_outlook_system_msg` ([frontend_config.yaml:169](../../backend/config/frontend_config.yaml#L169))
  and `genai_outlook_user_msg` ([frontend_config.yaml:170](../../backend/config/frontend_config.yaml#L170)).
- **Out of scope.** The future "AI drafts or retires trading agents from this data" pipeline. This entry only
  prepares durable inputs for it.
- Invariant: `news_headlines` is never truncated by the daily cycle, only topped up. A row older than the
  retention window is purged at most once per IST year. A display feed is never blank while any row exists:
  it falls back to the latest rows and is marked stale. Two different stories are never merged by the
  fingerprint or Jaccard check. `MarketOutlook` gets at most one Gemini generation per IST day, and only from
  the background cycle, never from a live request.
  Tests: `backend/tests/test_news_daily_reset.py`, `backend/tests/test_market_news_shared_generation.py`,
  `backend/tests/test_market_outlook.py`.


## Hard rules (summary, moved from CLAUDE.md 2026-12-26)

Read these before touching this area; the sections below hold the full mechanism and tests.

- *News accumulates and never truncates; tighter dedup; 2-year*: `news_headlines` is never truncated by the daily cycle, only topped up. A row older than the retention window is purged at most once per IST year. A display feed is never blank while any …
- *Daily content give-up alert and quota-aware retries (2026-12-15)*: a content-cycle give-up emits one actionable alert per IST day (marker-deduped across restarts; a kill between the log record and the marker can repeat it once after restart); a Gemini 429 quota failure causes at most one Gemini call per IST day; `GET /api/market/outlook` reports `status`/`unavailable_days` instead of only placeholder text. Tests: `test_daily_content_giveup_alert.py`.
- *Gemini backup model (2026-12-15)*: market update and outlook retry once on `genai.fallback_model` (default `gemini-3.5-flash-lite`, blank = off) only on quota/overload; the quota block and give-up alert fire only if the fallback also fails. Tests: `test_genai_fallback_model.py`.
- *Claude-published Market summary (2026-12-21)*: a Claude publish never overwrites a same-day 'claude' row without `replace`; Gemini runs only after `market.claude_wait_until_ist` (flag `market.claude_primary_enabled`, default off); the outlook stays Gemini-only; payloads are portfolio-free. Tests: `test_claude_market_publish_2026_12_21.py`; guide `docs/guides/CLAUDE_MARKET_AGENT.md`.

## 2026-12-15 — give-up alert, quota-aware retries, outlook status

Confirmed on prod: from ~2026-12-03 Gemini returned `429 RESOURCE_EXHAUSTED` nightly, the cycle only logged a
WARNING, and nobody was told for ~18 days.
- **Classification.** `genai_api.classify_genai_error()` -> `quota_exhausted | server_overloaded | other`;
  `last_genai_failure()` exposes the class of the latest failure. `get_market_update`/`get_market_outlook` keep
  their `None`-on-failure contract.
- **Quota stops retries.** After a failed attempt classified `quota_exhausted`, `_daily_content_note_quota_failure()`
  writes `task_markers.daily_content_quota_block_date` (today, IST). The cycle then makes no further Gemini calls
  that IST day, including after a restart or deploy, and gives up immediately. The next IST day tries again.
  Call counts: quota failure = 1 Gemini call per IST day (was 6 per day, more with restarts). Non-quota failures
  (empty response, timeout) are unchanged: retry every 30 min until 08:00 IST (up to 6 per day per component).
  News (RSS, no Gemini) is unaffected. Outlook gating on market+news is unchanged.
- **Alert.** On give-up (08:00 IST, or immediately on quota), `_daily_content_giveup_alert()` logs ONE CRITICAL via
  the log-then-dispatch pipeline (`alert_event="daily_content_giveup"`, `source_type="process"`,
  `source_name="Daily content refresh"`, `action_required=True`, extras `genai_error_class`, `failed_days`).
  Dedupe marker `task_markers.daily_content_giveup_alert_date`. No dedicated agent: it falls through to
  ERROR_AGENT, and `action_required` forces email (same precedent as `pnl_tradebook_month_gap`).
- **Endpoint.** `GET /api/market/outlook` gains `status` (`ok|pending|unavailable`) and `unavailable_days`
  (`int|null`), computed per request by `compute_outlook_status()` from `cycle_date` (never cached; the placeholder
  text counts as never generated). `/api/market` is unchanged.
- Invariant: a content-cycle give-up always produces exactly one actionable alert per IST day, a Gemini quota
  failure never triggers more than one Gemini call per IST day, and the outlook endpoint reports staleness
  instead of only placeholder text.
  Tests: `backend/tests/test_daily_content_giveup_alert.py`.

## 2026-12-15 — backup model (gemini-3.5-flash-lite)

Operator decision: use flash-lite as backup. Free-tier Gemini quotas are counted per model, so a lighter model can still serve while the primary is exhausted.
- **Setting.** `genai.fallback_model` (string, default `gemini-3.5-flash-lite`, `/admin/settings` bucket genai; YAML default `genai_fallback_model`). Blank = disabled. Equal to the primary = disabled. No secrets or DB change needed on prod: the seed adds the default on boot.
- **Mechanism.** `genai_api._generate_with_fallback()` is shared by `get_market_update` and `get_market_outlook`. Primary `genai_model` first; if the failure classifies `quota_exhausted` or `server_overloaded`, the SAME request is retried once on the fallback. Other errors (safety block, bad request) never fall back. Empty-response behaviour is unchanged.
- **Request config.** The fallback call sends system instruction, google_search tool, temperature and max_output_tokens, but NO `thinking_config` (flash-lite does not think by default; avoids a parameter rejection on the recovery path).
- **Logging.** WARNING `[GENAI] primary model <x> quota exhausted - falling back to <y>`; INFO `content produced by fallback model <y>`. No API or user-visible change. `agent_ai.py` and `genai_helpers.py` do not share this helper and are unchanged.
- **Failure class.** The fallback's exception is the one recorded by `last_genai_failure()`. The daily-cycle quota block (`task_markers.daily_content_quota_block_date`) and give-up alert therefore fire only when the fallback also fails with quota (or none is configured); a successful fallback is the normal success path.
- **Call counts.** At most 2 Gemini model attempts per cycle attempt (each keeps the existing 3-try server-error retry); a quota day is still 1 attempt per IST day.
- Tests: `backend/tests/test_genai_fallback_model.py`.

## 2026-12-16 — resilient Market Update: provider chain, deterministic digest, status fields

Operator ask: the public Market page must not silently serve a weeks-old report when Gemini is down.
- **Provider chain (market update only).** Gemini primary -> `genai.fallback_model` (flash-lite) -> OPTIONAL backup provider.
  `genai_api.get_market_update(strict, backup_context)`; the backup runs only when `backup_context` (a portfolio-free
  verified-data block: index levels + public headlines, built by `background._market_backup_context()`) is supplied and the
  backup is configured. The failure class recorded by `last_genai_failure()` stays GEMINI's (so `task_markers.daily_content_quota_block_date`
  still fires and Gemini is still called at most once per quota day); it is cleared only when some provider returned content.
  The OUTLOOK deliberately does not use the backup: its Portfolio Impact section is the point of the outlook, so a portfolio-free
  version would be empty. It stays on primary + flash-lite.
- **Backup provider settings** (`/admin/settings`, bucket genai): `genai.backup_provider_enabled` (bool, default `false`),
  `genai.backup_base_url` (string, default `""`, must be `https://`; `/chat/completions` is appended), `genai.backup_model`
  (string, default `""`), `genai.backup_timeout_s` (int, default 40). Secret: `secrets.yaml` key `genai_backup_api_key`
  (sent only as a Bearer header). OpenAI-compatible chat completions via sync `httpx` forced to IPv4 (`local_address="0.0.0.0"`),
  strict timeout (connect 5 s). Failure logs carry only the exception class / HTTP status, never the key, URL or body.
- **Portfolio-free prompt, fail closed.** `genai_api.build_backup_market_prompt(now, data_context)` has no portfolio
  parameter. It removes the `portfolio:`/`{{PORTFOLIO_SYMBOLS}}` trailer and item "4. Portfolio Highlights" from the configured user
  message (renumbering item 5), swaps the "Gemini with Google Search grounding" disclaimer for "backup model from exchange data and
  news headlines", and raises `ValueError` (backup skipped) if `portfolio|holding|position|{{` still appears in system or user text.
- **Digest (non-AI last resort).** `market_digest.render_market_digest()` (pure) renders markdown whose first line is
  `Auto-generated snapshot — AI summary temporarily unavailable`, sections Market Summary (NIFTY 50, BANK NIFTY, SENSEX, INDIA VIX
  from the last two stored `ohlcv_daily` bars via `get_or_fetch_daily(db_only=True)`, no broker call), Top Movers (latest
  `movers_snapshots` row), Market Events (latest 8 headlines from `news_headlines`) and Macro Snapshot (config `macros`, USD/INR from the live FX table; entries
  older than 180 days omitted). Each item degrades independently; an all-empty digest is never published. No account identifiers by
  construction. MCX GOLD/CRUDE front-month levels are NOT included (needs a symbol-resolver + broker/quote read; omitted on purpose).
  Stored in the same `market_report` row with `generated_by='digest'`.
- **Persistence.** `market_report.generated_by VARCHAR(16) NULL` ('ai' | 'digest'; NULL = legacy, treated as AI) via
  `database._migrate_market_report_generated_by` (`ADD COLUMN IF NOT EXISTS`, no backfill). `_save_market_row` now returns bool.
- **Cycle.** The digest is published ONLY at the give-up point (quota-blocked, or >= 08:00 IST), never on the first failed pass (a
  digest row makes today "done" and would end the AI retries of a transient failure). It never overwrites a report generated today by AI.
  `market_done` is true for an AI success OR a digest. Restart idempotency comes from the existing "generated today" check. Outlook
  gate: the outlook is attempted only when today's market report is AI (`digest_only` days skip it) and, as before, not on a
  quota-blocked day (the outlook has no backup provider). The give-up alert still fires once per IST day and says "Only the
  auto-generated market snapshot (no AI summary) was published today"; failed-days is computed from the outlook's last AI date.
- **GET /api/market additive fields** (computed per request by `market.compute_market_status`, never cached; defaults decode old
  payloads): `status` `"ok"|"pending"|"stale"`, `age_days` int|null, `generated_by` `"ai"|"digest"|null`. Example:
  `{"content":"…","cycle_date":"2026-12-15","refreshed_at":"…","stale":false,"source":"live","status":"stale","age_days":1,"generated_by":"digest"}`.
  `ok` = cycle_date is today; `pending` = behind only because it is before 08:00 IST; `stale` = older after the window; the
  unavailable placeholder gives `age_days: null`. Dev passes prod's three fields through unchanged (only dev's own DB fallback computes).
- **Admin refresh.** `POST /api/admin/market/refresh` (`MarketAdminController`, `admin_guard`; AuditMiddleware logs the POST). Runs
  one AI chain + digest attempt ignoring the quota-block marker; at most once per 10 minutes (marker
  `task_markers.market_admin_refresh_last_at`, also stamped on failure; 429 with retry seconds); 409 while one runs; 403 on dev.
  Response `{"outcome":"ai|digest|none","status":"ok|pending|stale","age_days":int|null,"generated_by":"ai|digest|null"}`.
- **Health.** `GET /api/admin/health` gains `content: {market:{cycle_date,age_days,generated_by,status}, outlook:{…}}` (additive).
- Invariants: the backup provider never receives portfolio or account text; a backup failure never masks Gemini's quota class; a
  digest never replaces an AI report generated the same day and is never published before the give-up point; GET /api/market
  status is never cached.
  Tests: `backend/tests/test_market_resilience_2026_12_16.py`.

- **Startup gate for the daily content cycle (2026-12-20).** `_task_market` always hydrates the cache from the DB, but
  spawns `_daily_content_refresh_cycle` only inside 05:30-08:00 IST (`_startup_spawn_window_open`,
  `market_content.py`). The cycle itself returns immediately before 05:30. An out-of-window restart (00:20, 14:00) calls no
  Gemini and publishes no digest; the 05:30 wake-up in `data_refresh.py` still spawns the cycle, so nothing is lost.
  Cause: a 12-19 prod deploy at 00:20 ran 18 attempts between 00:26 and 08:07. Tests: `test_market_startup_window_gate_2026_12_20.py`.

**Dated market history (2026-12-20)** — `market_report` / `market_outlook` stay single id=1 "latest" rows and every
reader is unchanged. Alongside them, append-only `market_report_history` / `market_outlook_history`
([models_market_history.py](../../backend/api/models_market_history.py)) keep one row per `cycle_date` (UNIQUE) for later
AI pattern analysis. Written by `write_market_history()` ([helpers/market_history.py](../../backend/api/helpers/market_history.py)),
called right after the id=1 commit in `_save_market_row` (covers AI and digest publishes) and `_save_outlook_row`.
- Upsert rule (`ON CONFLICT (cycle_date) DO UPDATE`): an `ai` row replaces any row for that day; a non-`ai` row
  (digest/fallback) only replaces a non-`ai` row, never an AI row. Legacy NULL `generated_by` is stored as `ai`.
- Best-effort: a history failure logs a masked WARNING and never fails the real persist. `input_hash` is a sha256 of
  prompt inputs when the caller supplies one (hash only, never text); currently NULL for the daily cycle.
- Read: `GET /api/admin/history/market-history?kind=report|outlook&limit=` (`cap_guard("view_audit")`, newest first,
  max 400) and the read-only MCP tool `get_market_history` ([mcp/market_history_tools.py](../../backend/mcp/market_history_tools.py),
  on the research-chat allow-list). Tests: `test_market_history_2026_12_20.py`.
- Invariant: history is a log, never a source for the live Market tabs; an AI row is never overwritten by a digest.


## 2026-12-21 — Claude publishes the daily Market summary; Gemini chain is the timed backup

- **Mechanism.** A scheduled external Claude agent (Sonnet 5.5) uses the MCP server: `get_market_inputs()` (GET `/api/admin/market/inputs`: verified indices + public headlines + the portfolio-free house prompt pair from `build_backup_market_prompt`, disclaimer attributed to Claude; movers are deliberately NOT supplied) then `publish_market_report(content, model="claude-sonnet-5-5", replace=False)` (POST `/api/admin/market/publish`). Both routes are `admin_guard`, prod-only (dev serves prod's report). Code: `routes/market_publish.py`, `mcp/claude_market_tools.py`, gating in `background_tasks/claude_market.py`.
- **Validation (400, never echoes content).** model starts `claude-`; 300..20000 chars; first line is the `### ` heading of section 1 (no title or date stamp); text must not match `genai_api._BACKUP_FORBIDDEN` (portfolio / holding / position(s): the report is portfolio-free). Emphasis markers are stripped with the Gemini path's `_clean_genai_markdown`.
- **Persistence.** Same `market_report` row and dated `market_report_history` row as Gemini, with `generated_by='claude'` and the model recorded; cache is primed (not invalidated) and `market_updated` is broadcast. A 'claude' row replaces a same-day 'ai' or 'digest' row. Status/age_days treat 'claude' exactly like 'ai'; the frontend badge only special-cases 'digest'. History: `PRIMARY = ('ai','claude')` may replace any row, non-primary never replaces a primary row.
- **Gating settings** (`/admin/settings`, bucket genai): `market.claude_primary_enabled` (default false, so nothing changes until flipped) and `market.claude_wait_until_ist` (default `06:45`, malformed -> default, clamped to 07:59). While enabled, before the deadline and with no 'claude' row today, `_dc_market_step` skips the Gemini attempt (no quota note, no digest) and `gate_sleep()` replaces the 30-minute sleep with a 60-second DB-only poll that returns early when the row appears or the deadline passes (never longer than 30 minutes; cancellation propagates). The news step and outlook run each pass as before. After the deadline the existing chain (fallback model, backup provider, digest) runs unchanged.
- **Chat allow-list.** `publish_market_report` is in `lab_chat.DENIED_TOOLS`; only `get_market_inputs` is offered to the in-app research chat. No confirm-token step: an unattended agent cannot satisfy one; the admin guard and validation are the gate.
- **Invariants.** A Claude publish never overwrites a same-day 'claude' row without `replace=true` (409). Gemini only runs after the wait deadline (or when the flag is off / Gemini quota is already blocked for the day). The outlook stays Gemini-only (it contains portfolio impact). Neither the MCP tools nor the routes carry portfolio, holdings, positions or account text. Tests: `test_claude_market_publish_2026_12_21.py`. Operator/agent guide: `docs/guides/CLAUDE_MARKET_AGENT.md`.

## 2026-12-24 — backup covers the outlook, startup catch-up at any hour, dev persists prod's copy (#48)

Amends the 2026-12-16 section ("the OUTLOOK deliberately does not use the backup" no longer holds).
- **Backup for the outlook.** `genai_api.get_market_outlook(..., backup_context)` hops to the same single backup config
  (one base_url / model / key) after Gemini primary + flash-lite fail, on the same exception path as the market update, with the
  same failure-class handling (Gemini's class stays recorded unless some provider produced content). Builder:
  `genai_backup_outlook.build_backup_outlook_prompt(now, data_context, headlines)`, no portfolio and no market-report parameter
  (the stored report can carry a "Portfolio Highlights" section, so it is never forwarded). It drops the "Portfolio Impact" item and the
  `market_report` / `portfolio` blocks, swaps the disclaimer to "backup model ... from exchange data and news headlines", and fails closed
  (`ValueError`, hop skipped) if the system/user template still matches the forbidden-word guard. Data (verified index block via
  `_market_backup_context()`, public headlines) is appended after the guard. A backup outlook therefore has no portfolio-impact section.
- **Startup catch-up.** `_task_market` outside 05:30-08:00 IST calls `market_startup_catchup.spawn_startup_catchup()`: prod only, single
  flight on `_DAILY_CONTENT_TASK`, skipped on a quota-blocked IST day and while the Claude gate is active. It acts when today has no AI
  (non-digest) market row or no outlook row, so a digest-only day retries the AI on restart. One market attempt, news, one outlook attempt,
  no loop. Digest and the give-up alert happen only at the give-up point (>= 08:00 IST, or quota after 05:30); the alert stays
  marker-deduped to once per IST day. The in-window path and the scheduled cycle are unchanged.
- **Dev persists prod's copy.** `fetch_from_prod(..., persist='market'|'outlook')` writes each successful loopback payload into dev's own
  `market_report` / `market_outlook` row via `dev_content_persist.persist_proxied` (loopback HTTP only, never on prod, never raises).
  Keyed by `cycle_date`: a newer row is never overwritten, an identical copy is a no-op, a prod digest never replaces an AI copy of the
  same cycle. Frozen (`snapshot-fallback`) copies are not re-persisted.
- Invariants unchanged: the backup never receives portfolio/account text; digest only at the give-up point and never over a same-day AI
  report; quota block honoured; prod is the sole generator.
  Tests: `test_backup_outlook_2026_12_24.py`, `test_market_startup_catchup_2026_12_24.py`, `test_dev_content_persist_2026_12_24.py`.

## 2026-12-24 — backup provider failures are named, logged and alerted (#51)

- Every backup attempt logs ONE line `[GENAI-BACKUP] attempt outcome=ok|failed class=<c> http=<n>` (`genai_backup_diag.py`); classes: `billing`, `auth`, `rate_limit`, `timeout`, `bad_model`, `server_error`, `empty_response`, `other`. Only status, exception class and a billing-keyword check on a 400-char slice of the error body are used; the key, URL, prompt and body are never logged.
- The give-up alert appends `Backup provider: <class>. <fix hint>.`; `POST /api/admin/market/refresh` returns `backup_failure`. A `billing`/`auth` failure also raises its own CRITICAL `alert_event=genai_backup_failed` once per IST day (marker `task_markers.genai_backup_alert_date`, `background_tasks/market_backup_alert.py`), fired from `_daily_content_note_quota_failure`.
- `/api/market` (public) deliberately does not carry the backup class. Tests: `test_backup_provider_diag_2026_12_24.py`.

## 2026-12-24 — digest index figures carry their age (#49)

A digest whose oldest index figure is one or more sessions old (weekdays strictly between its close date and today) renders a bold `STALE DATA: ... from the <date> close, N sessions old` banner above the Market Summary, and `compute_market_status` reports `status="stale"` with `age_days` = calendar days since that close, even when the cycle date is today. Recomputed per request from the stored text (`market_digest.digest_figures_status`), so a stored digest keeps ageing. Generation order and the digest-only-at-give-up rule are unchanged; holidays are not modelled (a holiday adds one extra warning, never a missing one). Tests: `test_digest_stale_figures_2026_12_24.py`.

## 2026-12-26 — restart retries on a quota-blocked day (#48)

A prod restart is treated as if the server had been down during the content window: `startup_catchup_once` no longer returns early when `task_markers.daily_content_quota_block_date` is today. With no AI market row (a digest does not count) or no outlook row it runs the chain again: Gemini, the flash-lite fallback, then the backup provider (Claude, `claude-*` models are sent without `temperature`), then the outlook. Cost: one extra Gemini attempt per restart on a blocked day (a 429 fails fast). The 05:30 cycle itself still honours the marker. Tests: `test_market_startup_catchup_2026_12_24.py::test_quota_blocked_day_still_retries_on_restart`.

## 2026-12-26 — the Claude backup uses the Gemini template with the portfolio (#48; supersedes the "portfolio-free backup" rule above)

Operator decision: the in-process backup provider receives the SAME `genai_user_msg` / `genai_outlook_user_msg` templates as Gemini, filled the same way (`_get_portfolio_details()` lines: symbol, qty, avg, ltp, P&L; no account ids; "Key underlyings" line; for the outlook also the stored market report and headlines). Only the disclaimer is swapped to "backup model ... from exchange data and news headlines". The guard now rejects unresolved `{{...}}` placeholders. `build_backup_market_prompt(now, ctx)` and `build_backup_outlook_prompt(now, ctx, headlines)` with no `portfolio_text` still return the stripped, portfolio-free form, which the external-agent publish route (`market_publish.py`, `get_market_inputs`) keeps using. Tests: `test_market_resilience_2026_12_16.py::TestBackupPrompt`, `test_backup_outlook_2026_12_24.py`.

## 2026-12-27 — market cycle owns the daily content (#132)

The `_daily_content_refresh_cycle` loop, its spawner and `gate_sleep` are gone; the business
functions it called are unchanged and run as `0530-all-start` tasks
(`backend/api/algo/market_cycle_start.py`). A restart gets one new attempt, the startup catch-up
(restart outside 05:30-08:00 IST) ignores the quota block, and the Claude publish gate is the
`gate` of `content_market`. See [market-cycle-framework.md](../features/market-cycle-framework.md)
section M.

- The once-a-day give-up and backup-provider alerts are logged before their marker is written
  (at-least-once: a kill between the two repeats the alert after restart). For the give-up alert, a
  failed marker write retries the write only within the same process.
- `content_digest` is done when everything is in, or when the give-up marker is set and a market
  row (digest or AI) is dated today; otherwise it retries every 30 minutes until midnight.
- `market_status_report`: once the send returned, only the marker write is retried; if it still
  fails the row ends `failed` ("report sent, ...") and is never re-sent.
