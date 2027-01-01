# Alert pipeline, routing, identity, agent consolidation

Moved verbatim from CLAUDE.md on 2026-12-15 (see CLAUDE.md "Reference index"). Read when working on this area.

**Rich-alert ntfy priority must come from the REAL triggering agent's tier, never hardcoded or from the dispatcher's own (2026-10-16)** —
`RICH_ALERT_AGENT` ([event_agents.py](../../backend/api/algo/event_agents.py)) is a generic multiplexer; its ntfy priority is not its own.
- `_v2_send_rich_alert()` ([agent_engine.py](../../backend/api/algo/agent_engine.py)) threads the real agent's `tier` into the log extras; `_dispatch_agent()` resolves ntfy priority from that tier via `_TIER_TO_NTFY_PRIORITY` (with `"info": "low"`), unless the channel sets an explicit priority.
- Records without a `tier` fall through to `_send_channel`'s `agent.tier` fallback unchanged.
- Invariant: a generic multiplexer agent (one that renders OTHER agents' alerts) must never use its own tier/hardcoded
priority for a per-record notification — only the real triggering agent's tier.
  Tests: `test_alert_golden.py::test_rich_alert_priority_resolved_from_tracked_tier`, `test_notification_header_and_priority.py::TestTierToNtfyPriorityMapping`. Full history: CLAUDE_HISTORY.md.

**Every alert leads with its origin; manual-sentinel classification; two dead alert paths fixed (2026-10-23)** —
- `resolve_origin(agent_id, agent_name)` ([`alert_utils.py:535`](../../backend/shared/helpers/alert_utils.py#L535)) returns the real name or `"manual"`; `format_notification_header()` ([`alert_utils.py:568`](../../backend/shared/helpers/alert_utils.py#L568)) always emits origin as line 1. Every `event_agents.py` renderer routes through it.
- `_classify_order_origin_label()` ([`alert_utils.py:1017`](../../backend/shared/helpers/alert_utils.py#L1017)) uses `resolve_origin()`. The postback CANCELLED alert in `_opp_send_cancel_alert()` ([`orders.py:802-818`](../../backend/api/routes/orders.py#L802)) was once a dead `send_ntfy_alert` call; the `background.py` producers now log through the event pipeline.
- Known imprecision: `_render_error()` ([`event_agents.py:244`](../../backend/api/algo/event_agents.py#L244)) is not order-scoped. Summaries and `generic_notice` bodies lead with an identity line now; see "Alert message format" below for the verified scope.
  Pointers: [alert_utils.py:603](../../backend/shared/helpers/alert_utils.py#L603) (`Agent: {name} (#{id})`), [background.py:6203-6213](../../backend/api/background.py#L6203) (`TICKER_RECOVERED_AGENT`), [orders.py:802-818](../../backend/api/routes/orders.py#L802), [event_agents.py:244](../../backend/api/algo/event_agents.py#L244), [alert_utils.py:1017](../../backend/shared/helpers/alert_utils.py#L1017).
- Invariant: origin is always line 1 of every outbound message. A manual order shows the same origin
on every alert for that order, never `manual` on one and `[Agent]` on another.
  Full history: CLAUDE_HISTORY.md.

**Order display shows the same "Agent: manual / Agent: {name}" origin as alerts (2026-10-31)** —
`AlgoOrderInfo.agent_origin` ([`orders_helpers.py`](../../backend/api/routes/orders_helpers.py)) is resolved by the same `resolve_origin()` ([`alert_utils.py:608`](../../backend/shared/helpers/alert_utils.py#L608)) alerts use.
- Built in `_chase_row_to_info()` ([`orders.py:588`](../../backend/api/routes/orders.py#L588)) from `_fetch_agent_name_map()`; drafts always resolve to `"manual"`. Frontend: a separate `agent:` chip on `OrderCard.svelte`, distinct from the `origin:` chip (`order.source`).
- `agent_origin` defaults to `"manual"`, never `None`/`""`.
- Invariant: an order's displayed agent and that order's own alert "Agent: ..." line are resolved
by the identical function and can never disagree.
  Tests: `test_order_agent_origin_2026_10_31.py`, `orderCardAgentChip.test.js`, and
  `test_order_source_persistence.py` (`AlgoOrder.source` persistence behind the `origin:` chip). Full history: CLAUDE_HISTORY.md.

**Alert routing hygiene — chase re-quote suppression, self-alerted ERROR gate, masking (2026-10-23)** —
- A chase's own re-quote CANCELLED is recognised by `_opp_cancel_is_own_chase_requote()` ([`orders.py:909`](../../backend/api/routes/orders.py#L909)) and does not page; `_opp_send_cancel_alert()` ([`orders.py:940`](../../backend/api/routes/orders.py#L940)) gates on it. Fail-safe: a lookup error still alerts.
- Callers that already alert tag their log call `extra={"self_alerted": True}`; `_error_agent_self_alerted()` ([`event_agents.py:2173`](../../backend/api/algo/event_agents.py#L2173)) gates ERROR_AGENT only. Current callers: [`chase.py:2333-2341`](../../backend/api/algo/chase.py#L2333), [`actions_live.py:752-759`](../../backend/api/algo/actions_live.py#L752).
- Kite postback DB-write failures log at WARNING. Chase-path alerts mask account numbers at the source (`_ch_abort_ambiguous_place_timeout`), with defence in depth in `order_failure_messages()` ([`alert_utils.py:1045`](../../backend/shared/helpers/alert_utils.py#L1045)).
- Invariant: a routine, self-resolving chase event never pages the operator. A genuine cancel, error
or failure always does, and an account number never reaches a channel unmasked.
  Full history: CLAUDE_HISTORY.md.

**generic_notice HTML leak (2026-10-23; commit `cb9d24d0`) — superseded 2026-10-25** — Historical: an HTML-vs-plain slot split for `generic_notice` bodies. Telegram and ntfy are plain text now, so no HTML slot is built anywhere (see "Alert message format" below).
Invariant (historical, superseded 2026-10-25): a renderer that takes a body which may contain HTML
must split plain and HTML slots. It must never hand a tagged body to an escape-fallback path.
  Full history: CLAUDE_HISTORY.md.

**Alert channels resolved by a routing tree, not hardcoded per agent (2026-10-24)** — Seeded event agents carry a `priority` token, not a channel list. `resolve_channels()` in [alert_routing.py](../../backend/api/algo/alert_routing.py) ([:236](../../backend/api/algo/alert_routing.py#L236)) takes the first match of: (1) a `BREACH` record's `out[4]` channels; (2) non-empty `agent.events` ([event_agents.py:609](../../backend/api/algo/event_agents.py#L609)); (3) `_PER_SLUG_OVERRIDES` ([alert_routing.py:55](../../backend/api/algo/alert_routing.py#L55)); (4) `_TIER_DEFAULTS` ([alert_routing.py:183](../../backend/api/algo/alert_routing.py#L183)) on `priority`; (5) `CATCH_ALL_CHANNELS` ([alert_routing.py:222](../../backend/api/algo/alert_routing.py#L222)).
- Per-slug rows are required; the Alertmanager shape is specific rules first, general last. Empty `events` means "use the tree", not silence. Existing DBs keep stored `events` until a `SEED_VERSION` bump ([event_agents.py:1451-1458](../../backend/api/algo/event_agents.py#L1451)); fresh DBs insert `events=[]` ([event_agents.py:1446-1450](../../backend/api/algo/event_agents.py#L1446)).
- `USER_REGISTERED_AGENT` ([event_agents.py:1203](../../backend/api/algo/event_agents.py#L1203)) gets its tags from `_registration_alert_extra()` ([auth.py:258](../../backend/api/routes/auth.py#L258)). The 12 bare `routes/auth.py` calls carry `_AUTH_INTERNAL_TAGS` ([auth.py:215](../../backend/api/routes/auth.py#L215)) so they never fall back to alert shape.
- `AgentInfo.resolved_channels` ([routes/agents.py:160](../../backend/api/routes/agents.py#L160)) is additive display via `_event_agent_resolved_channels()` ([agents.py:631](../../backend/api/routes/agents.py#L631)); `events` is never written by the display path. `delete_agent()` ([agents.py:1599](../../backend/api/routes/agents.py#L1599)) refuses seeded event agents (`is_builtin_event`, [agents.py:170](../../backend/api/routes/agents.py#L170)). `SEED_VERSION` 2→3 activated the tree ([event_agents.py:1307](../../backend/api/algo/event_agents.py#L1307)).
- `agent ai refine` write-back guards: `_cmd_ai_refine` ([routes/agents.py:2053](../../backend/api/routes/agents.py#L2053)); `_ai_refine_actions_safe_to_write()` ([agents.py:902](../../backend/api/routes/agents.py#L902)); `_ai_refine_lifespan_safe_to_write()` ([agents.py:940](../../backend/api/routes/agents.py#L940)); `trade_mode` absent from `_AI_REFINE_WRITABLE_FIELDS` ([agents.py:721](../../backend/api/routes/agents.py#L721)).
- `Agent.priority` ([models.py:1223](../../backend/api/models.py#L1223)) is excluded from `compute_seed_spec_hash()` ([event_agents.py:1349](../../backend/api/algo/event_agents.py#L1349)). `log(name=..., tags=...)` stores `route_name`/`route_tags` ([actions.py:1290](../../backend/api/algo/actions.py#L1290)).
- `deploy-sync-alert` routes to the dedicated `telegram_deploy` channel only ([alert_routing.py:117-119](../../backend/api/algo/alert_routing.py#L117)).
- Invariant: a refine never removes a destructive action, downgrades lifespan, or flips trade mode unless the instruction names that field; the keyword checks only pick the message, the field and clamp-effect checks are the boundary.
- Invariant: the display path never writes `events`, and a seeded event agent cannot be deleted.
  Pointers: [event_agents.py:1303](../../backend/api/algo/event_agents.py#L1303) (`SEEDED_AGENTS`), [event_agents.py:1302](../../backend/api/algo/event_agents.py#L1302) (`UNROUTED_ALERT_AGENT`), [auth.py:884](../../backend/api/routes/auth.py#L884), [agent_ai.py:251](../../backend/api/algo/agent_ai.py#L251), [agent_ai.py:65](../../backend/api/algo/agent_ai.py#L65), [database.py:1158](../../backend/api/database.py#L1158), [event_agents.py:1307](../../backend/api/algo/event_agents.py#L1307), [scripts/alert_seed_audit.py](../../scripts/alert_seed_audit.py), [automation/+page.svelte](<../../frontend/src/routes/(algo)/automation/+page.svelte>), [event_agents.py:2959](../../backend/api/algo/event_agents.py#L2959).
- Invariant: channel selection lives in `alert_routing.py`, never in a detector agent's spec. Specific rules run before generic ones, and a record that resolves to nothing reaches the catch-all rather than being dropped. An alert must carry explicit `tags` and `alert_event`, so it is never alert-shaped by logger name.
- Alert-channel collapse (2026-10-25): 16 `kind='event'` detectors retired (deactivated, never deleted) and replaced by three generic channel agents (`alert-channel-telegram`/`-ntfy`/`-email`) plus `event_agents.ALERT_EVENT_DISPATCH`, derived (never retyped) from the retired specs. Seven stay dedicated: `agent-alert-rich`, `cycle-breach-alert`, `unrouted-alert-catch-all`, `deploy-sync-alert`, `market-summary`, `error-alert`, `visitor-report-alert`. Channel agents use `_dispatch_channel_agent()` and the `only_channel` param of `_dispatch_record_channels()`. Full design: `docs/specs/ALERT_AGENTS_DESIGN.md` §3.22.
- Invariant: a channel agent never sends a channel absent from its matched event's own verbatim
list, and `ALERT_EVENT_DISPATCH` is read, never hand-retyped, from the retired specs' own data.

**Amended 2026-12-03 (operator: "market open and close alerts should not reach email. exp day
and close alerts only should reach email.") — a `kind='cycle'` agent's own `events` field has
never controlled real delivery; this fix adds the opt-in mechanism that lets ONE cycle agent
narrow its channels without touching any other.** Confirmed live-incident finding, via a prod
`log_events` `channel-send-trace` read: EVERY cycle agent (BUILTIN_AGENTS threshold/notify-only
agent — every loss agent, every expiry agent, `market-open-nse`, `market-preclose-mcx-v2`,
`market-preclose-nonmcx`, all of them) renders through the ONE generic multiplexer,
`RICH_ALERT_AGENT`/`agent-alert-rich` ([event_agents.py:2521](../../backend/api/algo/event_agents.py#L2521)),
whose own fixed `_PER_SLUG_OVERRIDES["agent-alert-rich"]` row (telegram+ntfy+email, `gate: False`,
always-on) is what every cycle agent actually sent through — never that triggering agent's own
`events`. `market-open-nse`, whose stored `events` carries no email entry at all, still emailed on
its 2026-12-03 09:15 IST fire. The module's own docstring frames this table as "the ONE place a
`kind='event'` agent's rendered output resolves to a channel set" — a cycle agent was genuinely
out of its original scope.
- **Fix: an opt-in per-triggering-agent override, consulted only by the rich-alert renderer.**
  `alert_routing.override_for_slug(slug)` ([alert_routing.py](../../backend/api/algo/alert_routing.py))
  returns a deep copy of a `_PER_SLUG_OVERRIDES` row, or `None`. `event_agents.py:_render_rich_alert()`
  looks up `rec["extra"]["agent_slug"]` (already set unconditionally by `agent_engine.py`'s "Agent
  [...] alert recorded" log call) and, when a row exists, returns a 5-tuple with that row as `out[4]`
  — `_dispatch_agent()`'s own per-record channel path (`len(out) > 4`) — instead of the plain 4-tuple
  that falls back to `agent-alert-rich`'s blanket set. `None` (no row — the overwhelming majority of
  cycle agents) is a complete no-op: every agent without an explicit row (every loss/expiry agent
  included) keeps its exact pre-fix behavior.
- **Three new opt-out rows**, mirroring `agent-alert-rich`'s own shape minus `email` (telegram + ntfy,
  both `gate: False`, no hardcoded ntfy priority so tracked-tier resolution is unaffected):
  `market-open-nse`, `market-preclose-mcx-v2`, `market-preclose-nonmcx`.
- **The two directly-dispatched `kind='event'` agents lost email the ordinary way** (no cycle-agent
  mechanism needed — their own channel resolution already worked correctly): `market-status-alert`
  (`MARKET_STATUS_ALERT_AGENT["events"]`, `SEED_VERSION` 14→15) and `market-summary`
  (`_PER_SLUG_OVERRIDES["market-summary"]`, no DB migration needed — this table is read live).
- **Expiry alerts are unaffected, by design** — no opt-out row was added for any of the eight expiry
  agents (`expiry-day-{mcx,nse}-preclose-alert`, `expiry-day-{mcx,nse}-itm-auto-close`,
  `expiry-day-{mcx,nse}-morning-preview`, `expiry-{nfo,mcx}-risk-alert`); they keep reaching email
  through `agent-alert-rich`'s unchanged default.
- **Known-stale cosmetic field, left alone on purpose.** `market-preclose-mcx-v2`'s own `events` list
  in `agent_engine.py` still lists `email` — it is display-only for a cycle agent and was never the
  real control; editing it would be a no-op either way. Its `long_name` (which DOES force-sync to an
  already-seeded row) was corrected to drop "+email". No comparable display-string existed for
  `market-open-nse`/`market-preclose-nonmcx` (neither ever listed email in their shared defaults).
- Invariant: a cycle agent's real delivery channels are `agent-alert-rich`'s fixed set UNLESS that
  agent has an explicit row in the new opt-in sub-table, consulted only by `_render_rich_alert()` via
  `override_for_slug()` — adding a row there can only ever narrow ONE named agent, never any other.
  Tests: `backend/tests/test_market_open_close_email_routing_2026_12_03.py`,
  `backend/tests/test_alert_golden.py::test_summary_matches_the_pre_migration_dispatch`,
  `backend/tests/test_alert_routing.py`, `backend/tests/test_alert_routing_tree_activation.py`,
  `backend/tests/test_market_status_alert.py`.

**Alert message format — plain text everywhere, origin line first, dedicated deploy channel, forced email for action-required (2026-10-25)** —
- **Plain text, no HTML in Telegram or ntfy.** `_send_telegram()` ([alert_utils.py:218](../../backend/shared/helpers/alert_utils.py#L218)) sends no `parse_mode`; `dispatch_payload()` builds `telegram_msg` without markup ([alert_utils.py:682-685](../../backend/shared/helpers/alert_utils.py#L682)). Email keeps its HTML body (`_email_message`).
- `webhook/notify_deploy.py` is Telegram-only ([notify_deploy.py:106-110](../../webhook/notify_deploy.py#L106)).
- **Origin line first.** `format_notification_header()` ([alert_utils.py:587](../../backend/shared/helpers/alert_utils.py#L587)) emits `Agent:`/`Source:` as line 1; renderers in [event_agents.py](../../backend/api/algo/event_agents.py) (`_render_chase_cancel`, `_render_partial_gtt`, `_render_template_attach`, `_render_order_correction`, `_render_gtt_not_accepted`, `_render_error`) and `_render_order_failure` ([alert_utils.py:1085](../../backend/shared/helpers/alert_utils.py#L1085)) lead with it; MCP pings at [routes/lab.py:1141-1143](../../backend/api/routes/lab.py#L1141). See "Alert header layout" below.
  - Summaries lead with a process or agent identity (`Source: Market summary` from [background.py:8725-8730](../../backend/api/background.py#L8725); `Agent: {name} (#{id})` via the `send_summary` DSL action). `generic_notice` producers set `source_type="process"` ([background.py:6377](../../backend/api/background.py#L6377), [:6489](../../backend/api/background.py#L6489), [:6788](../../backend/api/background.py#L6788), [:8563](../../backend/api/background.py#L8563)).
- Visitor report Telegram body is plain text (`_summary_text()`, [backend/scripts/visitor_report.py:770](../../backend/scripts/visitor_report.py#L770)).
- **`telegram_deploy` channel.** `CHANNELS["telegram_deploy"]` ([event_agents.py:563](../../backend/api/algo/event_agents.py#L563)) reads `telegram_bot_token_deploy`/`telegram_chat_id_deploy`, falling back to `telegram_bot_token`/`telegram_chat_id`. Only `deploy-sync-alert` routes to it ([alert_routing.py:117-119](../../backend/api/algo/alert_routing.py#L117)).
- `partial-gtt-alert` ([alert_routing.py:70-73](../../backend/api/algo/alert_routing.py#L70)) and `template-attach-high` ([:80-83](../../backend/api/algo/alert_routing.py#L80)) list `telegram`; `gtt-not-accepted-alert` ([:153-155](../../backend/api/algo/alert_routing.py#L153)) is still ntfy-only.
- **Forced email for action-required records.** `_apply_action_required_email_gate()` ([event_agents.py:1847](../../backend/api/algo/event_agents.py#L1847)) appends `{"channel": "email", "enabled": True, "gate": False}` when `extra["action_required"] is True` and no email entry exists.
- **Alerts tab merges `alert`-tagged `LogEvent` rows.** `GET /api/admin/alerts/history` ([routes/alerts.py:222](../../backend/api/routes/alerts.py#L222)) merges `LogEvent` rows tagged `alert` via `_build_log_alert_stmt` ([routes/alerts.py:161](../../backend/api/routes/alerts.py#L161)) and `_log_event_to_alert()` ([:194](../../backend/api/routes/alerts.py#L194)). A merged row gets `id = -event.id` ([:201](../../backend/api/routes/alerts.py#L201)) so ids never collide with `AgentEvent`.
- Alert-worthy log lines carry the `alert` catalog token ([agent_grammar.yaml:1534](../../backend/config/grammars/agent_grammar.yaml#L1534)); `rich_alert` and `breach` are deliberately not tagged, since their `AgentEvent` rows already exist.
- **Logger name matters.** `alert_utils` is in `_SKIP_PREFIXES` ([log_store.py:29](../../backend/shared/helpers/log_store.py#L29)), so records logged through its own `logger` never reach `log_events` or dispatch. Dispatch-triggering logs use `_DISPATCH_LOGGER` ([alert_utils.py:93](../../backend/shared/helpers/alert_utils.py#L93)) instead (the same non-skip-listed name as `_EVENTS_LOGGER`).
- Invariant: any log call meant to trigger event-agent dispatch must use a logger name outside `_SKIP_PREFIXES`; `_DISPATCH_LOGGER`/`_EVENTS_LOGGER` is that one, shared convention — never log-and-dispatch through a module's own skip-listed `logger`.
  Tests: `test_log_store.py::test_order_failure_and_summary_records_reach_the_queue`; `backend/tests/test_alert_agent_dsl_examples.py` (illustrative fixtures).
  Pointers: [alert_utils.py:218](../../backend/shared/helpers/alert_utils.py#L218), [alert_utils.py:264-266](../../backend/shared/helpers/alert_utils.py#L264), [alert_utils.py:682-685](../../backend/shared/helpers/alert_utils.py#L682), [event_agents.py:452](../../backend/api/algo/event_agents.py#L452), [event_agents.py:501](../../backend/api/algo/event_agents.py#L501), [alert_utils.py:319](../../backend/shared/helpers/alert_utils.py#L319), [notify_deploy.py:77-87](../../webhook/notify_deploy.py#L77), [notify_deploy.py:106-110](../../webhook/notify_deploy.py#L106), [notify_deploy.py:90-91](../../webhook/notify_deploy.py#L90), [alert_utils.py:587](../../backend/shared/helpers/alert_utils.py#L587), [alert_utils.py:1085](../../backend/shared/helpers/alert_utils.py#L1085), [alert_utils.py:1126](../../backend/shared/helpers/alert_utils.py#L1126), [visitor_report.py:770](../../backend/scripts/visitor_report.py#L770), [event_agents.py:563](../../backend/api/algo/event_agents.py#L563), [event_agents.py:508-523](../../backend/api/algo/event_agents.py#L508), [alert_routing.py:117-119](../../backend/api/algo/alert_routing.py#L117), [alert_routing.py:70-73](../../backend/api/algo/alert_routing.py#L70), [alert_routing.py:80-83](../../backend/api/algo/alert_routing.py#L80), [alert_routing.py:153-155](../../backend/api/algo/alert_routing.py#L153), [event_agents.py:1847](../../backend/api/algo/event_agents.py#L1847), [event_agents.py:685](../../backend/api/algo/event_agents.py#L685), [event_agents.py:823](../../backend/api/algo/event_agents.py#L823), [routes/alerts.py:222](../../backend/api/routes/alerts.py#L222), [routes/alerts.py:161](../../backend/api/routes/alerts.py#L161), [routes/alerts.py:194](../../backend/api/routes/alerts.py#L194), [routes/alerts.py:201](../../backend/api/routes/alerts.py#L201), [routes/alerts.py:297](../../backend/api/routes/alerts.py#L297), [routes/alerts.py:315](../../backend/api/routes/alerts.py#L315), [agent_grammar.yaml:1534](../../backend/config/grammars/agent_grammar.yaml#L1534), [log_store.py:29](../../backend/shared/helpers/log_store.py#L29), [log_store.py:217](../../backend/shared/helpers/log_store.py#L217), [alert_utils.py:93](../../backend/shared/helpers/alert_utils.py#L93), [alert_utils.py:1193](../../backend/shared/helpers/alert_utils.py#L1193), [alert_utils.py:918](../../backend/shared/helpers/alert_utils.py#L918), [app_message.py:145-220](../../backend/shared/helpers/app_message.py#L145). Full history: CLAUDE_HISTORY.md.
- Invariant: an outbound Telegram or ntfy message is plain text with no markup. The identity line is line 1 of every event-renderer message. The only header-less fallback is a `dispatch_payload()` call with neither an agent pair nor a process pair. A deploy-sync notice reaches only `telegram_deploy`. An action-required record always reaches email. An Alerts-tab row never collides with an `AgentEvent` id.

**Trailing action-agent + alert-agent tag on every alert (2026-10-31; superseded in layout by the four-slot tag under "Alert identity SSOT")** —
`_send_channel(ch, out, agent, rec=None)` ([event_agents.py:649](../../backend/api/algo/event_agents.py#L649)) appends the tag line. Helpers in `event_agents.py`: `_alert_agent_source_slug()` (prefers the retired detector's `source_slug` so the 3 channel agents show one label), `_tag_token()` (sanitises to `[A-Za-z0-9_]+` for Telegram hashtags), `_agent_tag_line()` and `_agent_pill_html()` (email badges). Both action-agent values come from `resolve_origin()`.
- Invariant: an alert's displayed action-agent and alert-agent values are resolved by the identical
functions this module's other alert text already uses — never a second, independent lookup. A
collapsed alert type's 3 generic channel agents always agree on the SAME alert-agent label for one
record, via `source_slug`, never 3 different ones.
- `_relabel_agent_label_to_alert()` ([alert_utils.py:739](../../backend/shared/helpers/alert_utils.py#L739)) is a kept no-op (a single place to change the label back), with live callers at [:514](../../backend/shared/helpers/alert_utils.py#L514), [:517](../../backend/shared/helpers/alert_utils.py#L517) and [:984](../../backend/shared/helpers/alert_utils.py#L984).
- Re-deriving any of this entry's text costs real test-suite time: ~35 tests across `test_alert_golden.py` (incl. 2 SHA-pinned email-body hashes), `test_event_agents.py`, `test_alert_agent_dsl_examples.py` and `test_alert_channel_collapse.py` assert exact rendered text/hashes that must be regenerated from the real dispatch output, never hand-computed, whenever this wording changes.
  Full history: CLAUDE_HISTORY.md.

**Alert header layout — two lines on Telegram and ntfy, `Agent:`/`Source:` labels only (2026-11-03)** — Do not re-apply the one-line `Alert: {name} (#{id})` form without a fresh operator decision.
- Telegram and ntfy: identity on line 1 (`Agent: {name} (#{id})`, `Agent: manual`, `Agent #{id}`, or `Source: {process}[ triggered manually|by {agent}]`), `[SIM]`/`[REPLAY]` bracket and dual-tz timestamp on line 2 ([alert_utils.py:997-1008](../../backend/shared/helpers/alert_utils.py#L997)). `format_notification_header()` ([alert_utils.py:775-839](../../backend/shared/helpers/alert_utils.py#L775)) returns the two-line header.
- Email subject ([alert_utils.py:482-492](../../backend/shared/helpers/alert_utils.py#L482)) carries `Agent:`/`Source:` and branch/mode tags, and appends the timestamp only when not already present (2026-11-08).
- Email data `<td>` cells wrap ([alert_utils.py:2060-2063](../../backend/shared/helpers/alert_utils.py#L2060)); `<th>` stays `nowrap` ([:2046](../../backend/shared/helpers/alert_utils.py#L2046)).
- Invariant: on Telegram and ntfy, identity is line 1 and the timestamp is line 2. The only identity labels
are `Agent:` and `Source:`. The email subject never carries the timestamp twice.
  Tests: [test_alert_golden.py](../../backend/tests/test_alert_golden.py), [test_dispatch_payload_title_and_subject.py](../../backend/tests/test_dispatch_payload_title_and_subject.py), [test_rich_alert_custom_message.py](../../backend/tests/test_rich_alert_custom_message.py), [test_alert_header_identity_2026_11_03.py](../../backend/tests/test_alert_header_identity_2026_11_03.py). Full history: CLAUDE_HISTORY.md.

**Email DSL table cells wrap instead of overflowing (2026-11-18, commit `31a7c505`)** — Email DSL table cells wrap their text so a forced `table-layout:fixed` cannot spill past the background.
- [`format_html_table.py`](../../backend/api/algo/grammar_tokens/format_html_table.py) `_html_table()`: `th_style` ([`:45`](../../backend/api/algo/grammar_tokens/format_html_table.py#L45)), `td_style` ([`:51`](../../backend/api/algo/grammar_tokens/format_html_table.py#L51)) and `td_total_style` ([`:61`](../../backend/api/algo/grammar_tokens/format_html_table.py#L61)) use wrapping, not `nowrap`; `td_alt_style` ([`:53`](../../backend/api/algo/grammar_tokens/format_html_table.py#L53)) inherits by `str.replace`.
- Invariant: a table-cell `white-space` wrap fix must be applied to every style literal in the function,
including a total or alternating row that does not inherit from the base. Otherwise the overflow
resurfaces only in the unfixed variant's rows.
  Full history: CLAUDE_HISTORY.md.

**Alert-agent consolidation — `gtt-orphan-cancelled-alert` and `app-message-alert` folded into `ALERT_EVENT_DISPATCH`; `expiry-nfo-risk-alert` absorbs `expiry-mcx-risk-alert` (2026-11-19; commit `220ed4fb`)** — Second fold of the 2026-10-25 alert-channel collapse. The mechanism is unchanged. A retired detector's spec goes into `_COLLAPSED_DETECTOR_SPECS` ([event_agents.py:2988](../../backend/api/algo/event_agents.py#L2988)), and `ALERT_EVENT_DISPATCH` is derived from it, never retyped. Counts: `SEEDED_AGENTS` 16→14, `ALERT_EVENT_DISPATCH` 18→20, `SEED_VERSION` 10→11 ([event_agents.py:2792](../../backend/api/algo/event_agents.py#L2792)).
- **Folded.** `gtt-orphan-cancelled-alert` ([event_agents.py:2746](../../backend/api/algo/event_agents.py#L2746)) and `app-message-alert` now dispatch through the three generic channel agents.
- **Stays dedicated.** `draft-sweep-alert` ([event_agents.py:2770](../../backend/api/algo/event_agents.py#L2770)) sends only to `telegram_info`. The channel agents' `only_channel` filter is an exact match, so that channel is unreachable through them. Same reason `visitor-report-alert`, `deploy-sync-alert` and `market-summary` stay dedicated. The exclusion comment sits above `_COLLAPSED_DETECTOR_SPECS` ([event_agents.py:3004](../../backend/api/algo/event_agents.py#L3004)).
- **`app-message-alert` needed a per-slug row first.** It had none and resolved via `_TIER_DEFAULTS["high"]`. Folding it without an override would have sent every CRITICAL AppMessage to zero channels, reopening the 2026-11-08 bug that `APP_MESSAGE_AGENT` exists to fix. The `_PER_SLUG_OVERRIDES` row was added first ([alert_routing.py:227](../../backend/api/algo/alert_routing.py#L227), rationale at [:217-226](../../backend/api/algo/alert_routing.py#L217)).
- **`expiry-nfo-risk-alert` absorbs `expiry-mcx-risk-alert`.** The NFO row was edited in place, not replaced by a new slug. Its condition is now `any[nfo_tree, mcx_tree]` ([agent_engine.py:2700](../../backend/api/algo/agent_engine.py#L2700)). Each branch keeps its own exchange-scoped pre-close suppression leaf. A shared outer suppression would let one exchange's pre-close window silence the other exchange's breach. `expiry-mcx-risk-alert` is removed from `_EXPIRY_RISK_AGENTS` ([agent_engine.py:2682-2698](../../backend/api/algo/agent_engine.py#L2682)).
- **Why in-place.** `_ae_prune_retired_builtins()` ([agent_engine.py:3536](../../backend/api/algo/agent_engine.py#L3536)) DELETES rows. The event-agent path only deactivates. Editing one slug in place keeps one row's history. Two new slugs would have lost both rows' history.
- **Upgrade trigger.** `_AE_CONTENT_MATCHED_COND_MIGRATIONS["expiry-nfo-risk-alert"]` ([agent_engine.py:3377](../../backend/api/algo/agent_engine.py#L3377)) holds the pre-merge `all[...]` tree. An already-seeded row still in that shape is force-upgraded. An operator-customised row is left alone.
- *Amended 2026-11-27 — the "`expiry-nfo-risk-alert` absorbs `expiry-mcx-risk-alert`" claim above
  is stale. `expiry-mcx-risk-alert` is LIVE again as its own exchange-pure agent. It was split back
  out 2026-11-26 (see "Amended 2026-11-26 — split exchange-pure" in the expiry section). Its spec is
  [agent_engine.py:3086](../../backend/api/algo/agent_engine.py#L3086), with topic `expiry_warning_mcx`
  at [:3090](../../backend/api/algo/agent_engine.py#L3090). The NFO-only `expiry-nfo-risk-alert` keeps
  its own topic `expiry_warning_nfo`. The absorb-and-retire described above is historical only.
  The split added its own value-gated migration for `name`, `description` and `topic`
  ([agent_engine.py:4238](../../backend/api/algo/agent_engine.py#L4238), `_ae_sync_expiry_risk_alert_split`).
  It touches only rows still at the exact pre-split stock values.
- Invariant: a builtin-agent slug removed from its own spec table is PRUNED (deleted), not deactivated. Prefer an in-place edit over a fresh slug whenever one row's history is worth keeping. A collapsed event-agent spec with no per-slug channel override must get one before the fold, or its dispatch channel list silently defaults to empty.

**Alert-agent audit, all 4 waves — every direct-send alert path converted to log+dispatch (2026-11-03)** — Every alert is generated by logging a tagged record through `_DISPATCH_LOGGER` and letting an `event_agents.py` agent render and route it. No `SEED_VERSION` bump was needed for brand-new slugs.
- Converted: 05:35 market-status report (`MARKET_STATUS_ALERT_AGENT`, `market-status-alert`); the `notify=` action param (later removed 2026-11-12, commit `0216d534`); the postback CANCELLED alert (`ORDER_CANCELLED_AGENT`, `_render_order_cancelled()`, which always renders a header since an order-scoped alert always has an actor). Wave 0 fixed headers for `send_summary()` and the `generic_notice` producers.
- Invariant: every alert in the system is now generated by logging a tagged record and letting
  `event_agents.py` render + route it — there is no remaining path that calls
  `_send_telegram`/`send_ntfy_alert`/`send_email`/`send_telegram_info` directly from outside
  `alert_utils.py`'s own low-level senders and `event_agents.py`'s channel dispatch. A future alert
  path must follow this same log-then-dispatch pattern, never add a new direct-send call site.
  Pointers: [actions_live.py](../../backend/api/algo/actions_live.py) (`_action_live_send_market_status`), [actions.py](../../backend/api/algo/actions.py) (`_al_notify_channels_for_log`, `_al_maybe_notify_action`), [orders.py](../../backend/api/routes/orders.py) (`_opp_cancel_alert_identity`, `_opp_send_cancel_alert`), [event_agents.py:2308](../../backend/api/algo/event_agents.py#L2308) (`ORDER_CANCELLED_AGENT`), [event_agents.py:596](../../backend/api/algo/event_agents.py#L596) (`_render_order_cancelled`), [alert_utils.py](../../backend/shared/helpers/alert_utils.py) (`send_summary`). Tests: `test_alert_header_identity_2026_11_03.py`, `test_market_status_alert.py`, `grammar_tokens/test_action_send_market_status.py`, `test_actions_notify.py`, `test_alert_routing_hygiene_2026_10_23.py`, `test_order_lifecycle_gaps.py`, `test_seeded_event_agents_frontend_fixture.py` (`:84`), `agentsEventAgentsRoundTrip.test.js`.

**No fabricated "manual" identity; `APP_MESSAGE_AGENT` ends a silent CRITICAL drop; explicit alert-agent label (2026-11-08)** —
- Unknown is not manual: `resolve_source()` ([alert_utils.py:733-734](../../backend/shared/helpers/alert_utils.py#L733)) renders `unknown` when the record has neither identity key; only a key present with `None` means manual.
- `APP_MESSAGE_AGENT` (`app-message-alert`, [event_agents.py:2309](../../backend/api/algo/event_agents.py#L2309)) gives CRITICAL app messages a real channel; `_route_sinks()` ([app_message.py:145-220](../../backend/shared/helpers/app_message.py#L145)) tags them `alert` with `self_alerted: True`. Test: `test_app_message_critical_delivery.py`.
- The dispatching agent's own label comes from `_resolve_tag_labels()` ([event_agents.py:1200](../../backend/api/algo/event_agents.py#L1200)): `#via_<slug>` for Telegram/ntfy, an `Alert agent:` pill for email.
- Several seeded renderers with no live producer are kept on purpose ([event_agents.py:2134](../../backend/api/algo/event_agents.py#L2134), [:2145](../../backend/api/algo/event_agents.py#L2145), [:2073](../../backend/api/algo/event_agents.py#L2073), [:2330](../../backend/api/algo/event_agents.py#L2330)); `order_correction` is live ([order_poll.py:213](../../backend/api/algo/order_poll.py#L213)).
- Invariant: an identity is never fabricated. A record with no identity key renders `unknown`, and only a
  key present with a `None` value renders `manual`. *Amended 2026-11-12:* a CRITICAL `alert_event` record is now consumed by an active agent or falls through to ERROR_AGENT, so it no longer depends on a seeded match. The alert-agent label is resolved by `_resolve_tag_labels()` only, never by a
  second lookup.
  Pointers: [alert_utils.py:733-734](../../backend/shared/helpers/alert_utils.py#L733), [event_agents.py:2173](../../backend/api/algo/event_agents.py#L2173), [app_message.py:145-220](../../backend/shared/helpers/app_message.py#L145), [event_agents.py:2352](../../backend/api/algo/event_agents.py#L2352), [event_agents.py:2134](../../backend/api/algo/event_agents.py#L2134), [event_agents.py:2145](../../backend/api/algo/event_agents.py#L2145), [event_agents.py:2073](../../backend/api/algo/event_agents.py#L2073), [event_agents.py:2330](../../backend/api/algo/event_agents.py#L2330), [order_poll.py:213](../../backend/api/algo/order_poll.py#L213), [event_agents.py:1200](../../backend/api/algo/event_agents.py#L1200), [event_agents.py:1016](../../backend/api/algo/event_agents.py#L1016), [event_agents.py:1198-1202](../../backend/api/algo/event_agents.py#L1198), [event_agents.py:1213](../../backend/api/algo/event_agents.py#L1213), [event_agents.py:1235-1240](../../backend/api/algo/event_agents.py#L1235), [alert_utils.py:1017](../../backend/shared/helpers/alert_utils.py#L1017), [event_agents.py:2352](../../backend/api/algo/event_agents.py#L2352). Tests: `test_resolve_source_2026_11_06.py`, `test_app_message_critical_delivery.py`.
  Full history: CLAUDE_HISTORY.md.

**Action-layer channel naming removed; alert agents are the only senders (commit `0216d534`, 2026-11)** —
Action agents and producers only log a tagged record; a seeded alert agent matches it, resolves channels via `alert_routing.py`, and sends.
- `notify=[...]` is removed; `_age_validate_action_entries` ([routes/agents.py](../../backend/api/routes/agents.py)) rejects it; `_migrate_agents_strip_notify_from_actions()` ([database.py:1278](../../backend/api/database.py#L1278)) strips stored values. `alert(...)`, `Agent.events` and `has_explicit_alert` remain the alert agent's own channel mechanism.
- Invariant: an action or producer never names a delivery channel. Only `alert_routing.py` does, and
  only an alert agent sends.

**Alert pipeline, third round — `order_failure` header, tag and Alerts row agree; CRITICAL `app_message` identity; `_error_agent_self_alerted` fall-through (2026-11-12)** —
- `order_failure` header, trailing tag and Alerts row all read `Source: Order failure ...` from the record's `extra` ([alert_utils.py:1616-1617](../../backend/shared/helpers/alert_utils.py#L1616)).
- CRITICAL `app_message` carries `source_type="process"`, `source_name="App message"` and a header ([app_message.py:254](../../backend/shared/helpers/app_message.py#L254), [event_agents.py:544-571](../../backend/api/algo/event_agents.py#L544)). `APP_MESSAGE_AGENT`'s `min_level` is INFO ([event_agents.py:2352](../../backend/api/algo/event_agents.py#L2352)).
- `_error_agent_self_alerted(agent, rec, all_agents=None)` ([event_agents.py:2173](../../backend/api/algo/event_agents.py#L2173)) skips ERROR_AGENT for a CRITICAL `alert_event` record only when another active agent's conditions match it ([:1830](../../backend/api/algo/event_agents.py#L1830)); otherwise the record falls through to ERROR_AGENT. Known test gap: no dedicated test pins the fall-through by name (`test_alert_routing_hygiene_2026_10_23.py:440` covers the skip).
- Notify-strip migration also covers `preamble` ([database.py:1278](../../backend/api/database.py#L1278)); `_age_validate_preamble_entries()` ([routes/agents.py:1301](../../backend/api/routes/agents.py#L1301)) runs on create and PATCH.
- Invariant: every alert identity is resolved from the record's `extra` through `resolve_source()`, so a
  header, its trailing tag and its Alerts row cannot disagree. A CRITICAL `alert_event` record is either
  consumed by an active agent or falls through to ERROR_AGENT. It is never dropped on the assumption
  that a consumer exists.
  Tests: `test_alert_golden.py::test_order_failure_golden_text_channels_and_html`, `test_app_message_critical_delivery.py` (both the identity-line and INFO-deploy tests), `test_app_message.py::test_route_sinks_logs_tagged_record_on_deploy_tag`, `test_migrate_agents_strip_notify.py::test_migrate_agents_strip_notify_also_covers_preamble_shape`, `test_actions_notify.py::test_age_validate_preamble_entries_rejects_notify_key`, `test_alert_routing_hygiene_2026_10_23.py:440`.
  Pointers: [alert_utils.py:1505](../../backend/shared/helpers/alert_utils.py#L1505), [alert_utils.py:1445-1446](../../backend/shared/helpers/alert_utils.py#L1445), [alert_utils.py:1567](../../backend/shared/helpers/alert_utils.py#L1567), [alert_utils.py:1616-1617](../../backend/shared/helpers/alert_utils.py#L1616), [app_message.py:254](../../backend/shared/helpers/app_message.py#L254), [app_message.py:241](../../backend/shared/helpers/app_message.py#L241), [event_agents.py:544-571](../../backend/api/algo/event_agents.py#L544), [event_agents.py:567-570](../../backend/api/algo/event_agents.py#L567), [event_agents.py:1738](../../backend/api/algo/event_agents.py#L1738), [event_agents.py:1540](../../backend/api/algo/event_agents.py#L1540), [event_agents.py:1830](../../backend/api/algo/event_agents.py#L1830), [event_agents.py:1930](../../backend/api/algo/event_agents.py#L1930), [event_agents.py:813-864](../../backend/api/algo/event_agents.py#L813), [routes/agents.py:1301](../../backend/api/routes/agents.py#L1301), [routes/agents.py:1510](../../backend/api/routes/agents.py#L1510), [routes/agents.py:1665](../../backend/api/routes/agents.py#L1665).
  Full history: CLAUDE_HISTORY.md.

**Temporary delivery trace on `_send_channel()` — audit-only, remove once answered (2026-11-18, commit `ff424d33`)** —
`_send_channel()` ([`event_agents.py:1277`](../../backend/api/algo/event_agents.py#L1277)) logs an INFO trace on channel success and a WARNING on failure, through `_EVENTS_LOGGER`. The block is marked TEMPORARY ([:1283](../../backend/api/algo/event_agents.py#L1283), [:1398-1425](../../backend/api/algo/event_agents.py#L1398)); remove it once the audit question is answered.
- Invariant: a delivery trace is never alert-shaped, or it feeds back
into the alert pipeline.
  Pointers: [event_agents.py:1294](../../backend/api/algo/event_agents.py#L1294), [event_agents.py:1431](../../backend/api/algo/event_agents.py#L1431), [event_agents.py:1443](../../backend/api/algo/event_agents.py#L1443).
  Full history: CLAUDE_HISTORY.md.

**Alert identity SSOT — `resolve_source()` separates "who triggered it" from "which process produced it" (2026-11-06)** —
Three independent identity roles, each with one resolver: action/trigger (`resolve_origin()`, [alert_utils.py:608](../../backend/shared/helpers/alert_utils.py#L608)); process (`resolve_source()`, [alert_utils.py:665](../../backend/shared/helpers/alert_utils.py#L665), from the record's `source_type`/`source_name`); alert agent (`_alert_agent_source_slug()`, [event_agents.py](../../backend/api/algo/event_agents.py)).
- `resolve_source(extra)` returns `(label_word, label_sentence, process_tag, action_tag)`. Branch 1 (`source_type` in `process`/`error` with a `source_name`) gives `Source: {process}` with the trigger folded into one sentence (`triggered manually` / `triggered by {agent}`); the trigger is resolved only when an `agent_id`/`agent_name` KEY is present. Branch 2 gives `Agent: ...`, or `unknown` when neither key is present.
- `format_notification_header()` ([alert_utils.py:753](../../backend/shared/helpers/alert_utils.py#L753)) only renders what `resolve_source()` returns; `dispatch_payload()` resolves identity via `_dp_resolve_identity()` ([alert_utils.py:820](../../backend/shared/helpers/alert_utils.py#L820)).
- Order-scoped renderers (`_render_chase_cancel`, `_render_partial_gtt`, `_render_template_attach`, `_render_order_correction`, `_render_gtt_not_accepted`, `_render_order_cancelled` at [event_agents.py:596](../../backend/api/algo/event_agents.py#L596)) pass `trigger_known=_order_scope_trigger_known(x)` ([event_agents.py:884-899](../../backend/api/algo/event_agents.py#L884)). `_render_order_correction`'s process name is `source.replace("-", " ")` ([order_poll.py:247](../../backend/api/algo/order_poll.py#L247)).
  Full history: CLAUDE_HISTORY.md.
- ERROR_AGENT catch-all: `_render_error()` ([event_agents.py:674](../../backend/api/algo/event_agents.py#L674)) takes its process name from the logger via `_error_catch_all_extra()` ([event_agents.py:902](../../backend/api/algo/event_agents.py#L902)), the same helper that feeds the trailing tag. An error is never "manual" unless it carries a real identity.
- Background producers log a literal `source_type="process"` plus `source_name` and never pass an identity key: ticker recovered/degraded ([background.py:6377](../../backend/api/background.py#L6377), [:6489](../../backend/api/background.py#L6489)), visitor report ([background.py:6788](../../backend/api/background.py#L6788)), deploy sync ([background.py:8563](../../backend/api/background.py#L8563)), market summary ([background.py:8725-8730](../../backend/api/background.py#L8725)), market status ([action_send_market_status.py:237](../../backend/api/algo/grammar_tokens/action_send_market_status.py#L237)). The renderer decides `trigger_known` by key presence (`_order_scope_trigger_known()`, [event_agents.py:1028](../../backend/api/algo/event_agents.py#L1028)), so such a producer never renders "triggered manually".
  Full history: CLAUDE_HISTORY.md.

**REMOVED — GTT unverified-tracked log identity (2026-11).** Its producer went with the Bracket/Template/GTT removal; the identity-model rule is unchanged — full history: CLAUDE_HISTORY.md.

**Trailing tag — four independent slots, deduped across all four (`_agent_tag_line` / `_agent_pill_html`).** Slots are action/manual, process, alert-agent and log-level.
- `_resolve_tag_labels()` ([event_agents.py:1200](../../backend/api/algo/event_agents.py#L1200)) builds the four labels for both Telegram/ntfy and email, so the channels cannot diverge. A slot that does not apply is omitted. `_dedup_source_labels()` ([event_agents.py:966](../../backend/api/algo/event_agents.py#L966)) drops repeats by tag token.
- The log-level slot is `_level_tag_for()` ([event_agents.py:948](../../backend/api/algo/event_agents.py#L948)). The ERROR_AGENT catch-all uses `_tag_source_extra()` ([event_agents.py:925](../../backend/api/algo/event_agents.py#L925)), gated on the render key.

**Log-level tag from the real tier (`0cbf300d`).** `_v2_send_rich_alert()` ([agent_engine.py:1896](../../backend/api/algo/agent_engine.py#L1896)) logs at the firing agent's tier level (`critical`→CRITICAL … `low`/`info`→INFO, [agent_engine.py:1887-1894](../../backend/api/algo/agent_engine.py#L1887)), never DEBUG, and sets `self_alerted=True` so `ERROR_AGENT` does not double-alert.

**Superseded and known gaps (2026-11-08).** Older "Alert identity" notes that named a fabricated `Agent: manual` line, a borrowed agent lookup, or the two-slot tag are superseded by the entries above. Remaining residual: the `tg_html` parameter name in `_mcp_ping` ([routes/lab.py:1119](../../backend/api/routes/lab.py#L1119)) is naming-only; dead renderers listed under "Deliberately kept" above are intentionally kept. Full detail: CLAUDE_HISTORY.md.
  Pointers: [event_agents.py:1026](../../backend/api/algo/event_agents.py#L1026), [event_agents.py:1046](../../backend/api/algo/event_agents.py#L1046), [event_agents.py:440](../../backend/api/algo/event_agents.py#L440), [event_agents.py:1847](../../backend/api/algo/event_agents.py#L1847), [event_agents.py:239](../../backend/api/algo/event_agents.py#L239), [event_agents.py:1200](../../backend/api/algo/event_agents.py#L1200), [event_agents.py:1028](../../backend/api/algo/event_agents.py#L1028), [alert_utils.py:646](../../backend/shared/helpers/alert_utils.py#L646), [alert_utils.py:855](../../backend/shared/helpers/alert_utils.py#L855), [alert_utils.py:820](../../backend/shared/helpers/alert_utils.py#L820), [alert_utils.py:1212](../../backend/shared/helpers/alert_utils.py#L1212), [alert_utils.py:1498-1499](../../backend/shared/helpers/alert_utils.py#L1498), [routes/auth.py:289](../../backend/api/routes/auth.py#L289), [template_attach.py:2129](../../backend/api/algo/template_attach.py#L2129) (removed 2026-11).

Invariant: every alert identity line and every trailing tag is resolved by `resolve_source()` and
`resolve_origin()`. No renderer or producer may compose a second, independent identity. A background
process is never shown as `Agent: manual`, and never as a fabricated trigger. A "triggered manually"
or "triggered by" phrase appears only when a real trigger key is present on the record. The header and
the trailing tag always agree, because both read the same `extra` dict through the same function.


**Alert evaluation and latching (2026-09)** — Agent condition evaluation in [`backend/api/algo/agent_engine.py`](../../backend/api/algo/agent_engine.py) enforces missing-vs-zero, per-leaf latching and deploy-survival hydration.

  **Missing-vs-zero convention:** Adapters and grammar resolvers return `None`, not `0`, for a genuinely absent funds/margin field. Applied to RAW broker columns (`cash`, `sod_cash`, `avail_margin`, `used_margin`, `collateral` via `_num_or_none()`, [`grammar.py:76–86`](../../backend/api/algo/grammar.py#L76-L86)); Dhan/Groww use `_dhan_num_or_none()` ([`dhan.py:1591–1601`](../../backend/brokers/adapters/dhan.py#L1591-L1601)) and `_gf_or_none()` ([`groww.py:1475–1490`](../../backend/brokers/adapters/groww.py#L1475-L1490)).
  - Extended to display routes: `FundsRow` fields are `float | None` ([`routes/funds.py`](../../backend/api/routes/funds.py)); frontend `fundsAggregate.js` returns `null` only when `fundRows` is empty; `fmtMoney` renders `null → '—'`.
  - Invariant: a missing broker field survives the API response and is preserved in `FundsRow`; frontend null-guard (`fmtMoney` line 579) renders `null → '—'`.

  
  **Per-leaf latch with hysteresis and escalation:** `_V2_LATCH`, keyed by `(agent_slug, metric, scope, account)`, holds one latch per leaf per account. Recovery re-arms only past the band `thr − worse_dir × 0.2 × |thr|` (`_v2_recovered_past_band()`, [`agent_engine.py:86–105`](../../backend/api/algo/agent_engine.py#L86-L105)). Escalation uses `_v2_leaf_should_fire()` ([`agent_engine.py:108–151`](../../backend/api/algo/agent_engine.py#L108-L151)). `_v2_apply_recovery()` runs every tick, before escalation gating. An absent key (fetch timeout/failure/empty frame) is never treated as recovered.
  
  **Deploy-survival hydration:** `_v2_hydrate_latch()` ([`agent_engine.py:2170`](../../backend/api/algo/agent_engine.py#L2170)) seeds `_V2_LATCH` once per process from the current session's `agent_events` rows (`triggered` and `triggered_suppressed`) via `_hydrate_latch_from_rows()` ([`agent_engine.py:206–230`](../../backend/api/algo/agent_engine.py#L206-L230)). `_maybe_reset_v2_state()` wipes the latch at the session reset (`session_date_of`, not calendar midnight; #61).
  
  **Cash token.** The `cash` metric reads live available cash (`live_cash`, [`routes/funds.py:31`](../../backend/api/routes/funds.py#L31)); `sod_cash` keeps the start-of-day reading.

  **Kind classification must consider the leaf's operator (2026-09-28, commit 36aba654).** `_v2_derive_kind(metric, op)` ([`backend/api/algo/agent_engine.py`](../../backend/api/algo/agent_engine.py)) classifies a floor breach only for `<`/`<=`. `_v2_format_threshold()` renders `abs() >= 1e8` as `"n/a"`. Scheduled info-tier agents (`fire_at_time` set) render as `"{agent.name} — Scheduled — {fire_at_time} IST"`.
  - Invariant: alert kind classification must never treat a schedule-only sentinel as a real threshold breach.
  Full history: CLAUDE_HISTORY.md.


**Alert-latch hydration bounded to the session at SQL level (2026-09-28)** — `_v2_hydrate_latch()` ([agent_engine.py:2170](../../backend/api/algo/agent_engine.py#L2170)) applies the `session_anchor` bound in SQL, so a restart reads one session's `agent_events`, not the full table.
Full history: CLAUDE_HISTORY.md.


**Every alert shows paper/sim/replay mode explicitly; live stays silent (2026-10-31)** — `dispatch_payload()`
([alert_utils.py]) derives the `[SIM]`/`[REPLAY]` tag, word prefix and warning banner from `sim_mode`/`replay_mode`, so callers pass only
the two booleans. Live (both False, no explicit `mode_tag`) resolves to `''` everywhere. `_agent_execution_mode_tag(agent, *, sim_mode, replay_mode)`
([agent_engine.py]) precedence is replay > sim > paper > live. The `send_summary` DSL action threads both flags; the cron-driven summary never passes them.
- Tests: `test_alert_mode_labeling.py`, `grammar_tokens/test_action_send_summary.py`.
- Invariant: a caller that knows its own `sim_mode`/`replay_mode` gets a correct tag/banner for free
  by passing them to `dispatch_payload()` — it must never need to pre-compute the bracket text
  itself unless it has agent-specific information (the paper case) that the base dispatcher lacks.

Full incident history: CLAUDE_HISTORY.md.


**ntfy urgent-repeat count made a live admin setting (default 1); latch-recovery clears now logged (2026-12-14; commit `2d802530e`)** —
- **Before.** `send_ntfy_alert()` hardcoded `urgent_repeat_count=3`, so every urgent alert sent three back-to-back
  ntfy pushes, compounding ntfy's own client-side repeat for urgent priority. Live effect: `loss-positions-total`
  fired 7 times on 2026-12-11, producing 21 pushes (see the `loss-positions-total` entry).
- **Fix.** `send_ntfy_alert()` ([alert_utils.py:1950-1954](../../backend/shared/helpers/alert_utils.py#L1950)) reads
  `alerts.urgent_repeat_count` through `settings.get_int(..., 1)` on every call, so changes apply without a
  deploy. The key is registered at [settings.py:100](../../backend/shared/helpers/settings.py#L100) with default 1. An
  explicit `urgent_repeat_count=` kwarg still overrides it. The repeat applies only when `priority == "urgent"`.
- **Latch diagnostics.** `_v2_apply_recovery()` ([agent_engine.py:228](../../backend/api/algo/agent_engine.py#L228)) logs one
  INFO line each time a per-leaf latch is cleared by recovery, so a re-fire after recovery can be explained
  after the fact. It is INFO rather than DEBUG, because the default levels would drop DEBUG. It uses
  `logger`, not `_DISPATCH_LOGGER`, so it never becomes alert-shaped.
- Invariant: the number of ntfy pushes per urgent alert is an operator setting, never a hardcoded constant. Every
  per-leaf latch clear is traceable from the logs.
- Tests: `backend/tests/test_alert_utils.py` (`TestSendNtfyAlertUrgentRepeatCountSetting`),
  `backend/tests/test_ntfy_alert.py` (`TestNtfyUrgentRepeatCountParameter`), `backend/tests/test_agent_latch.py`.



**Alert delivery restart-safety (2026-12-24, #25 GAP-19, 33, 34, 35, 38, 45, 51)** — a restart or a failed send must neither lose nor double an alert.
- **Close summary (GAP-19).** `close_window()` is a full 60 minutes even when the clamped winter trigger (23:59) runs it past midnight; `active_close_window()` ([post_market_markers.py](../../backend/api/helpers/post_market_markers.py)) returns the trading day the summary belongs to, so the marker and in-memory latch are keyed on that day and a post-midnight restart still sends it. The in-memory latch is set before `send_summary`, so a raise mid-send is never retried (it used to double-send); a fetch failure before the send still retries. The trading-day check is evaluated at the trigger instant, not at the post-midnight wall clock.
- **05:35 market-status report (GAP-33).** `task_markers.market_status_report_date` is written after a successful send (a deliberate agent pause still marks the day). A raise retries on the next 30 s tick, bounded to 3 attempts per day (`retry_allowed`); a delivery failure downstream of the log record (event-agent channel) is outside this marker.
- **Market-open alerts, per exchange (GAP-34).** [agent_fire_at.py](../../backend/api/algo/agent_fire_at.py): `market-open-nse` fires only on NSE trading days (09:15); the new `market-open-mcx` fires on MCX trading days (09:00, or 17:00 on an MCX holiday with an evening session), including an NSE holiday. A trading day is decided per exchange: special session > weekend > holiday list > the exchange's gate row (fails open). The fire time follows today's special-session start, and the window is 900 s so a late first cycle after a restart still reports the open (22 h cooldown keeps it to one fire). `market-open-mcx` has its own telegram+ntfy routing row in `alert_routing.py` (no email, like the NSE one). Other `fire_at_time` agents are unchanged.
- **Daily content give-up (GAP-35).** Already resolved by the #48 startup catch-up (`market_startup_catchup.py`): a restart after 08:00 makes one AI attempt, then the digest and the marker-deduped give-up alert.
- **Latch hydration (GAP-38).** `_v2_hydrate_latch()` marks itself done only on success; a failure is retried each cycle up to 5 times, then the process runs cold as before.
- **Dispatch replay (GAP-45).** Verified: `dispatch_rows` consumes freshly drained in-memory rows only; nothing reads `log_events`/`app_messages` back, and a failed insert drops the batch (never re-queues), so a restart cannot replay an alert. Pinned by `test_alert_dispatch_no_replay_2026_12_24.py`.
- **Weekly visitor Telegram (GAP-51).** [visitor_weekly.py](../../backend/api/background_tasks/visitor_weekly.py): `task_markers.visitor_weekly_sent_date` holds the Sunday report day whose digest went out; a startup within 48 h after a missed Sunday send sends it once.
- Invariant: a done-marker is written only after the send it guards; a retry budget is bounded; a mid-send raise is never retried into a double send.
- Tests: `test_close_summary_window_2026_12_24.py`, `test_market_status_marker_after_send_2026_12_24.py`, `test_market_open_alert_window_2026_12_24.py`, `test_latch_hydration_retry_2026_12_24.py`, `test_alert_dispatch_no_replay_2026_12_24.py`, `test_visitor_weekly_catchup_2026_12_24.py`.

## Hard rules (summary, moved from CLAUDE.md 2026-12-26)

Read these before touching this area; the sections below hold the full mechanism and tests.

- *Rich-alert ntfy priority must come from the REAL triggering*: a generic multiplexer agent (one that renders OTHER agents' alerts) must never use its own tier/hardcoded priority for a per-record notification — only the real triggering agent's tier.
- *Every alert leads with its origin; manual-sentinel classific*: origin is always line 1 of every outbound message. A manual order shows the same origin on every alert for that order, never `manual` on one and `[Agent]` on another.
- *Order display shows the same "Agent: manual / Agent: {name}"*: an order's displayed agent and that order's own alert "Agent: ..." line are resolved by the identical function and can never disagree.
- *Alert routing hygiene*: a routine, self-resolving chase event never pages the operator. A genuine cancel, error or failure always does, and an account number never reaches a channel unmasked.
- *generic_notice HTML leak*: a renderer that takes a body which may contain HTML must split plain and HTML slots. It must never hand a tagged body to an escape-fallback path.
- *Alert channels resolved by a routing tree, not hardcoded per*: a refine never removes a destructive action, downgrades lifespan, or flips trade mode unless the instruction names that field; the keyword checks only pick the message, the field and …
- *Alert channels resolved by a routing tree, not hardcoded per*: the display path never writes `events`, and a seeded event agent cannot be deleted.
- *Alert channels resolved by a routing tree, not hardcoded per*: channel selection lives in `alert_routing.py`, never in a detector agent's spec. Specific rules run before generic ones, and a record that resolves to nothing reaches the catch-all rather …
- *Alert channels resolved by a routing tree, not hardcoded per*: a channel agent never sends a channel absent from its matched event's own verbatim list, and `ALERT_EVENT_DISPATCH` is read, never hand-retyped, from the retired specs' own data.
- *Amended 2026-12-03 (operator: "market open and close alerts*: a cycle agent's real delivery channels are `agent-alert-rich`'s fixed set UNLESS that agent has an explicit row in the new opt-in sub-table, consulted only by `_render_rich_alert()` via …
- *Alert message format*: any log call meant to trigger event-agent dispatch must use a logger name outside `_SKIP_PREFIXES`; `_DISPATCH_LOGGER`/`_EVENTS_LOGGER` is that one, shared convention — never …
- *Alert message format*: an outbound Telegram or ntfy message is plain text with no markup. The identity line is line 1 of every event-renderer message. The only header-less fallback is a `dispatch_payload()` call …
- *Trailing action-agent + alert-agent tag on every alert*: an alert's displayed action-agent and alert-agent values are resolved by the identical functions this module's other alert text already uses — never a second, independent lookup. A …
- *Alert header layout*: on Telegram and ntfy, identity is line 1 and the timestamp is line 2. The only identity labels are `Agent:` and `Source:`. The email subject never carries the timestamp twice.
- *Email DSL table cells wrap instead of overflowing*: a table-cell `white-space` wrap fix must be applied to every style literal in the function, including a total or alternating row that does not inherit from the base. Otherwise the overflow …
- *Alert-agent consolidation*: a builtin-agent slug removed from its own spec table is PRUNED (deleted), not deactivated. Prefer an in-place edit over a fresh slug whenever one row's history is worth keeping. A collapsed …
- *Alert-agent audit, all 4 waves*: every alert in the system is now generated by logging a tagged record and letting `event_agents.py` render + route it — there is no remaining path that calls …
- *No fabricated "manual" identity; `APP_MESSAGE_AGENT` ends a*: an identity is never fabricated. A record with no identity key renders `unknown`, and only a key present with a `None` value renders `manual`. *Amended 2026-11-12:* a CRITICAL `alert_event` …
- *Action-layer channel naming removed; alert agents are the on*: an action or producer never names a delivery channel. Only `alert_routing.py` does, and only an alert agent sends.
- *Alert pipeline, third round*: every alert identity is resolved from the record's `extra` through `resolve_source()`, so a header, its trailing tag and its Alerts row cannot disagree. A CRITICAL `alert_event` record is …
- *Temporary delivery trace on `_send_channel()`*: a delivery trace is never alert-shaped, or it feeds back into the alert pipeline.
- *Superseded and known gaps*: every alert identity line and every trailing tag is resolved by `resolve_source()` and `resolve_origin()`. No renderer or producer may compose a second, independent identity. A background …
- *Alert evaluation and latching*: a missing broker field survives the API response and is preserved in `FundsRow`; frontend null-guard (`fmtMoney` line 579) renders `null → '—'`.
- *Alert evaluation and latching*: alert kind classification must never treat a schedule-only sentinel as a real threshold breach.
- *Every alert shows paper/sim/replay mode explicitly; live sta*: a caller that knows its own `sim_mode`/`replay_mode` gets a correct tag/banner for free by passing them to `dispatch_payload()` — it must never need to pre-compute the bracket text itself …
- *ntfy urgent-repeat count made a live admin setting (default*: the number of ntfy pushes per urgent alert is an operator setting, never a hardcoded constant. Every per-leaf latch clear is traceable from the logs.
