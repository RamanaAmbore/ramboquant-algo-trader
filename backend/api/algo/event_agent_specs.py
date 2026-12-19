"""Seeded event-agent specs (pure data), extracted from event_agents.py."""
from backend.api.algo import alert_routing


CHASE_CANCEL_AGENT = {
    "slug": "chase-cancel-alert",
    "name": "Chase cancel unconfirmed",
    # 2026-10-25 tag-unification — see FILL_AGENT's comment above.
    # Producer (`chase.py`) already tags `["chase", "alert"]`.
    "conditions": {"log": {"tag": "alert", "min_level": "CRITICAL",
                           "where": {"alert_event": "cancel_unconfirmed"}}},
    # 2026-10 routing-tree plan — channel selection moved to
    # `alert_routing.py`'s per-slug override table (verbatim-identical
    # to the telegram+ntfy(urgent) list this dict used to carry
    # directly; see that table's own comment for the "one of the most
    # severe alert types" rationale this `priority` token reflects).
    "priority": "urgent",
    "actions": [{"type": "render", "render": "chase_cancel"}],
}

PARTIAL_GTT_AGENT = {
    "slug": "partial-gtt-alert",
    "name": "Partial GTT placement",
    # 2026-10-25 tag-unification — see FILL_AGENT's comment above.
    # Producer (`orders_place.py`) already tags `["orders", "gtt", "alert"]`.
    "conditions": {"log": {"tag": "alert", "min_level": "CRITICAL",
                           "where": {"alert_event": "partial_gtt"}}},
    "priority": "urgent",
    "actions": [{"type": "render", "render": "partial_gtt"}],
}

TEMPLATE_ATTACH_URGENT_AGENT = {
    "slug": "template-attach-urgent",
    "name": "Template attach urgent",
    # 2026-10-25 tag-unification — see FILL_AGENT's comment above.
    # Both producers (`template_attach.py`) already tag
    # `["orders", "gtt", "alert"]`.
    "conditions": {"any": [
        {"log": {"tag": "alert", "min_level": "WARNING", "where": {"alert_event": "wing_unprotected"}}},
        {"log": {"tag": "alert", "min_level": "CRITICAL", "where": {"alert_event": "wing_hard_reject"}}},
    ]},
    "priority": "urgent",
    "actions": [{"type": "render", "render": "template_attach"}],
}

TEMPLATE_ATTACH_HIGH_AGENT = {
    "slug": "template-attach-high",
    "name": "Template attach high",
    # 2026-10-25 tag-unification — see FILL_AGENT's comment above.
    # Both producers (`template_attach.py`) already tag
    # `["orders", "gtt", "alert"]`.
    "conditions": {"any": [
        {"log": {"tag": "alert", "min_level": "WARNING", "where": {"alert_event": "wing_skip"}}},
        {"log": {"tag": "alert", "min_level": "WARNING", "where": {"alert_event": "wing_offset_skip"}}},
    ]},
    "priority": "high",
    "actions": [{"type": "render", "render": "template_attach"}],
}

ORDER_FAILURE_AGENT = {
    "slug": "order-failure-alert",
    "name": "Order failure",
    # 2026-10-25 tag-unification — see FILL_AGENT's comment above.
    # Producer (`alert_utils.py`) already tags `["orders", "alert"]`.
    "conditions": {"log": {"tag": "alert", "min_level": "WARNING",
                           "where": {"alert_event": "order_failure"}}},
    "priority": "urgent",
    "actions": [{"type": "render", "render": "order_failure"}],
}

ORDER_CORRECTION_AGENT = {
    "slug": "order-correction-alert",
    "name": "Order poll correction",
    # 2026-10-25 tag-unification — see FILL_AGENT's comment above.
    # Producer (`order_poll.py`) already tags `["orders", "alert"]`.
    "conditions": {"log": {"tag": "alert", "min_level": "WARNING",
                           "where": {"alert_event": "order_correction"}}},
    "priority": "urgent",
    "actions": [{"type": "render", "render": "order_correction"}],
}

TEMPLATE_GUARD_AGENT = {
    "slug": "template-guard-alert",
    "name": "Template guard",
    # 2026-10-25 tag-unification — see FILL_AGENT's comment above.
    # Producer (`template_attach.py`) already tags `["orders", "alert"]`.
    "conditions": {"log": {"tag": "alert", "min_level": "INFO",
                           "where": {"alert_event": "template_guard"}}},
    "priority": "high",
    "actions": [{"type": "render", "render": "template_guard"}],
}

TEMPLATE_ATTACH_FAIL_AGENT = {
    "slug": "template-attach-fail-alert",
    "name": "Template attach failed",
    # 2026-10-25 tag-unification — see FILL_AGENT's comment above.
    # Producer (`template_attach.py`) already tags `["orders", "alert"]`.
    "conditions": {"log": {"tag": "alert", "min_level": "WARNING",
                           "where": {"alert_event": "template_attach_fail"}}},
    "priority": "urgent",
    "actions": [{"type": "render", "render": "template_attach_fail"}],
}

MCP_PING_AGENT = {
    "slug": "mcp-ping-alert",
    "name": "MCP audit ping",
    # 2026-10-25 tag-unification — see FILL_AGENT's comment above.
    # Producer (`routes/lab.py`) already tags `["mcp", "alert"]`.
    "conditions": {"log": {"tag": "alert", "min_level": "INFO", "where": {"alert_event": "mcp_ping"}}},
    "priority": "info",
    "actions": [{"type": "render", "render": "mcp_ping"}],
}

DEPLOY_SYNC_AGENT = {
    "slug": "deploy-sync-alert",
    "name": "Deploy out of sync",
    "description": "Fires when a push lands on dev or main but the webhook "
                    "deploy on the other branch hasn't caught up.",
    # 2026-10-25 tag-unification — see FILL_AGENT's comment above.
    # Producer (`background.py`) now also tags `"alert"` (additive,
    # alongside its pre-existing "deploy" tag).
    "conditions": {"log": {"tag": "alert", "min_level": "WARNING",
                           "where": {"alert_event": "deploy_out_of_sync"}}},
    # 2026-10 operator instruction: ntfy removed — a deploy-out-of-sync
    # notice is a developer/ops concern, not something that should page
    # a phone. No replacement channel was requested; the per-slug
    # override in `alert_routing.py` for this slug is an empty list (the
    # agent still fires/renders/logs its condition match — see
    # `_dispatch_agent` — it simply has no channel to send to right
    # now). Add a channel there, not a new mechanism, if one is wanted
    # later.
    "priority": "medium",
    "actions": [{"type": "render", "render": "deploy_sync"}],
}

RICH_ALERT_AGENT = {
    "slug": "agent-alert-rich",
    "name": "Agent alert",
    "description": "Generic multiplexer — renders and delivers every other "
                    "cycle agent's own threshold/breach alert.",
    "conditions": {"log": {"tag": "agent", "min_level": "INFO", "where": {"alert_event": "rich_alert"}}},
    # 2026-10-16 fix (unchanged by the routing-tree migration) — no
    # hardcoded ntfy priority. This agent fans out EVERY other agent's
    # alerts (it's a generic multiplexer, always tier="medium" itself),
    # so a hardcoded "urgent" here forced send_ntfy_alert's 3x-repeat-send
    # behavior onto every single alert regardless of the real triggering
    # agent's own tier — live incident: a routine info-tier scheduled
    # notification (market-open-nse) pushed 3 ntfy alerts. _dispatch_agent
    # resolves the real priority from the record's own carried-through
    # `tier` (see _v2_send_rich_alert's logged extras) — this agent's own
    # `priority` field below is unrelated (routing-table matcher key
    # only, never passed to the ntfy send itself).
    "priority": "medium",
    "actions": [{"type": "render", "render": "rich_alert"}],
}

SUMMARY_AGENT = {
    "slug": "market-summary",
    "name": "Market summary",
    "description": "Sends the scheduled market-open/close funds and "
                    "positions summary.",
    # 2026-10-25 tag-unification — see FILL_AGENT's comment above.
    # Producer (`alert_utils.py`) now also tags `"alert"` (additive,
    # alongside its pre-existing "summary" tag).
    "conditions": {"log": {"tag": "alert", "min_level": "INFO", "where": {"alert_event": "summary"}}},
    "priority": "info",
    "actions": [{"type": "render", "render": "summary"}],
}

BREACH_AGENT = {
    "slug": "cycle-breach-alert",
    "name": "Cycle breach",
    "description": "Renders a cycle agent's own threshold-breach detail "
                    "(kind, value, account) when it fires.",
    "conditions": {"log": {"tag": "agent", "min_level": "INFO", "where": {"alert_event": "breach"}}},
    "events": [],
    "actions": [{"type": "render", "render": "breach"}],
}

# ─────────────────────────────────────────────────────────────────────
# Shared table for the `generic_notice` agents (council item 2, 2026-10).
#
# These 5 agents already share the identical renderer (`_render_deploy_sync`,
# registered under the `"generic_notice"` key) and differ only by
# tag/min_level/alert_event and their own channel list — the ONE place a
# "collapse" is actually free (see CLAUDE.md's "Net:" conclusion on the
# 6-agent council review). Per the UX review's explicit instruction, this
# collapses the MECHANISM, not the identity: each row below still builds
# its own separately-named, separately-toggleable `Agent` dict (same
# `slug`/`name` as before, same individual activate/deactivate on the
# Automation page, same per-row last-fired/count) — only the SOURCE of
# each dict's `conditions`/`events` moved from a ~15-line literal to one
# table row + a shared builder. Adding a 6th `generic_notice`-style alert
# in the future is a table row, not a new dict literal.
#
# The resulting `GTT_ASYMMETRIC_AGENT`/`OCO_DOUBLE_FIRE_AGENT`/
# `TICKER_RECOVERED_AGENT`/`TICKER_DEGRADED_AGENT`/`VISITOR_REPORT_AGENT`
# module-level dicts below are byte-identical in `conditions`/`actions`
# content to what this file used to spell out as 5 separate literals —
# confirmed by `test_event_agents.py`'s shared-table-sourcing regression
# test. Channel selection for each (previously this table's own
# `channels` key, fed straight into the built dict's `events`) moved to
# `alert_routing.py`'s per-slug override table in the 2026-10
# routing-tree plan — this table now carries a `priority` token per spec
# instead, matching every other migrated `SEEDED_AGENTS` entry.
_GENERIC_NOTICE_SPECS: tuple[dict, ...] = (
    {"slug": "gtt-asymmetric-alert", "name": "GTT asymmetric",
     "tag": "gtt", "min_level": "WARNING", "alert_event": "gtt_asymmetric",
     "priority": "high"},
    {"slug": "oco-double-fire-alert", "name": "OCO double-fire",
     "tag": "gtt", "min_level": "WARNING", "alert_event": "oco_double_fire",
     "priority": "urgent"},
    {"slug": "ticker-recovered-alert", "name": "Ticker recovered",
     "tag": "broker", "min_level": "INFO", "alert_event": "ticker_recovered",
     "priority": "high"},
    {"slug": "ticker-degraded-alert", "name": "Ticker degraded",
     "tag": "broker", "min_level": "WARNING", "alert_event": "ticker_degraded",
     "priority": "urgent"},
    {"slug": "visitor-report-alert", "name": "Visitor report",
     "tag": "visitor", "min_level": "INFO", "alert_event": "visitor_report",
     "priority": "info", "description": "Sends the periodic site-visitor traffic report."},
    # 2026-11-08 audit fix (item 9) — see `app_message.py:_route_sinks()`'s
    # own docstring for the root cause this closes: a CRITICAL
    # `AppMessage` matched `ERROR_AGENT`'s catch-all condition (enough to
    # look "routed"), but `_error_agent_self_alerted()` then refused to
    # let ERROR_AGENT actually send it — a silent, total drop. `tier`
    # "high" (not "critical") deliberately, since this is a catch-all
    # for ANY `AppMessage` that opts into alerting (error/critical level,
    # or a deploy/alert tag), not exclusively critical-severity events.
    #
    # 2026-11-08 audit fix (item 6, same day) — `min_level` lowered from
    # "WARNING" to "INFO". `app_message.py:_route_sinks()`'s own
    # `should_alert` gate deliberately treats a bare "deploy"/"alert" tag
    # match as alert-worthy at ANY level (pinned by
    # `test_app_message.py::test_route_sinks_logs_tagged_record_on_
    # deploy_tag`, an INFO-level case) — with this agent's `min_level`
    # still at "WARNING", an INFO-level tag-matched `AppMessage` would
    # pass that gate, get logged and tagged "alert", and then match
    # NO agent at all (this one's own condition would reject it, and the
    # unrouted catch-all also requires WARNING+) — silently dropped one
    # step later than the bug this spec originally closed. "INFO" is the
    # correct floor, not lower: the separate, unconditional DEBUG
    # structural exemption in `_dispatch_agent` already drops every
    # DEBUG-level record before any agent's `min_level` is consulted, so
    # there is no lower floor this condition could ever actually see.
    {"slug": "app-message-alert", "name": "App message alert",
     "tag": "alert", "min_level": "INFO", "alert_event": "app_message",
     "priority": "high",
     "description": "Catch-all delivery for any AppMessage (error/critical "
                     "infra event) logged via the unified AppMessage dispatcher."},
)


def _build_generic_notice_agent(spec: dict) -> dict:
    # 2026-10-25 tag-unification — the condition always matches on the
    # additive "alert" tag now, never `spec["tag"]` (the category tag,
    # e.g. "gtt"/"broker"/"visitor") — `where.alert_event` already
    # uniquely discriminates each of these 5 agents, so the category tag
    # was redundant. `spec["tag"]` is kept in the table purely as
    # documentation of which category tag each real producer (in
    # `background.py`) also still carries, additively, alongside "alert".
    # See FILL_AGENT's comment above for the shared rationale.
    return {
        "slug": spec["slug"],
        "name": spec["name"],
        "description": spec.get("description", ""),
        "conditions": {"log": {"tag": "alert", "min_level": spec["min_level"],
                               "where": {"alert_event": spec["alert_event"]}}},
        "priority": spec["priority"],
        "actions": [{"type": "render", "render": "generic_notice"}],
    }


GTT_ASYMMETRIC_AGENT = _build_generic_notice_agent(_GENERIC_NOTICE_SPECS[0])
OCO_DOUBLE_FIRE_AGENT = _build_generic_notice_agent(_GENERIC_NOTICE_SPECS[1])
TICKER_RECOVERED_AGENT = _build_generic_notice_agent(_GENERIC_NOTICE_SPECS[2])
TICKER_DEGRADED_AGENT = _build_generic_notice_agent(_GENERIC_NOTICE_SPECS[3])
VISITOR_REPORT_AGENT = _build_generic_notice_agent(_GENERIC_NOTICE_SPECS[4])
APP_MESSAGE_AGENT = _build_generic_notice_agent(_GENERIC_NOTICE_SPECS[5])

# `generic_notice_identity_extra()` / `_GENERIC_NOTICE_IDENTITY` (2026-11-03
# -> 2026-11-06) — DELETED. That mechanism resolved a fake-agent identity
# (a real `Agent` DB row's id/name) via a per-alert `get_agent_id_by_slug()`
# round-trip purely so `resolve_origin()`'s two-state model ("a real agent,
# or the literal 'manual'") had something to resolve. Every `generic_notice`
# producer in `background.py` now logs a literal `source_type="process"` +
# a real process name instead (operator SSOT instruction: "the source is
# process that generated error... keeping the name as agent is not
# correct") — see `resolve_source()` (alert_utils.py) for the replacement
# mechanism and `_render_deploy_sync()` above for how it's consumed. This
# removes a DB round-trip per alert for every one of these producers.


GTT_NOT_ACCEPTED_AGENT = {
    "slug": "gtt-not-accepted-alert",
    "name": "GTT not accepted",
    # 2026-10-25 tag-unification — see FILL_AGENT's comment above.
    # Producer (`template_attach.py`) already tags `["orders", "gtt", "alert"]`.
    "conditions": {"log": {"tag": "alert", "min_level": "ERROR",
                           "where": {"alert_event": "gtt_not_accepted"}}},
    "priority": "urgent",
    "actions": [{"type": "render", "render": "gtt_not_accepted"}],
}

FILL_AGENT = {
    "slug": "fill-alert",
    "name": "Fill alert",
    # 2026-10-25 tag-unification: condition tag moved from the category
    # ("orders") to the additive "alert" tag — `where.alert_event` already
    # uniquely discriminates this agent's producer (`fill_notify.py`,
    # tags=["orders", "alert"]), so the category tag was redundant. See
    # `SEED_VERSION`'s own comment for the full rationale shared by every
    # agent touched in this pass.
    "conditions": {"log": {"tag": "alert", "min_level": "INFO",
                           "where": {"alert_event": "filled", "mode": "live"}}},
    # 2026-10-23 chase robustness (fix #4) — a fill is FYI, never
    # action-required; ntfy channel removed from this seed (cosmetic —
    # the REAL enforcement is the binary action_required gate in
    # _dispatch_agent/_apply_action_required_ntfy_gate, which skips ntfy
    # for every fill record regardless of what's already seeded in the
    # `agents` DB table on an existing deployment).
    #
    # 2026-10 routing-tree plan — channel selection moved to
    # `alert_routing.py`'s per-slug override table (verbatim-identical
    # to the `events` list this dict used to carry directly). `priority`
    # is this agent's own severity token, consulted only as a fallback if
    # the per-slug override were ever removed — see `alert_routing.py`'s
    # module docstring for the full precedence order.
    "priority": "medium",
    "actions": [{"type": "render", "render": "fill"}],
}

USER_REGISTERED_AGENT = {
    "slug": "user-registered-alert",
    "name": "User registered",
    # 2026-10 operator-reported gap: `routes/auth.py`'s self-registration
    # endpoint already wrote a real log line for every new user
    # (`logger.info(f"Auth: registered ...")`), but with no
    # `extra={"tags": ..., "alert_event": ...}` at all — unlike every
    # other alert-producing log call in this codebase. It's not that
    # this condition failed to match; there was nothing for ANY event
    # agent to match against. Fixed at the source in `routes/auth.py`
    # (now tags `["auth"]`, `alert_event="user_registered"`, and builds
    # `title`/`body` for the shared `generic_notice` renderer, same
    # contract every other `generic_notice` caller in `background.py`
    # already follows). The pre-existing direct `send_email()` call in
    # `_notify_admins_new_registration()` is unrelated and unchanged —
    # this is an ADDITIVE Telegram+ntfy channel, not a replacement.
    # 2026-10-25 tag-unification (NOT in the original brief's own
    # enumeration — found during fresh verification and included here
    # under the brief's own stated rule "every agent except the 3
    # excluded ones"; flagged explicitly in this pass's own report).
    # `where.alert_event="user_registered"` already uniquely
    # discriminates this agent, so the "auth" category tag is redundant
    # the same way it is for every other migrated agent. Producer
    # (`routes/auth.py:_registration_alert_extra`) now also tags
    # `"alert"` (additive, alongside its pre-existing "auth" tag).
    "conditions": {"log": {"tag": "alert", "min_level": "INFO",
                           "where": {"alert_event": "user_registered"}}},
    # "high", not "urgent" — needs operator attention (approve/reject
    # the new account) but isn't time-critical the way a live-order
    # failure is; matches this codebase's existing priority convention
    # for "needs a look soon, not a 3x-repeat urgent push" alerts (e.g.
    # `TEMPLATE_ATTACH_HIGH_AGENT`/`GTT_ASYMMETRIC_AGENT`).
    "priority": "high",
    "actions": [{"type": "render", "render": "generic_notice"}],
}

UNROUTED_ALERT_AGENT = {
    "slug": "unrouted-alert-catch-all",
    "name": "Unrouted alert catch-all",
    "description": "Last-resort delivery for any alert that matched no "
                    "specific routing rule, so it is never silently dropped.",
    # Matches exactly the shape `_emit_unrouted_self_alert()` builds —
    # tag "alert" (a real, known alert tag; "agent" is still carried
    # additively too), the reserved `alert_event=_UNROUTED_ALERT_EVENT`
    # ("unrouted_alert"). This is the
    # one place the catch-all's self-alert actually reaches a real
    # channel — without an active agent matching this condition, the
    # self-alert would log correctly (captured by LogStoreHandler) but
    # never fire Telegram/ntfy/email, which is the exact silent-failure
    # mode council item 5 exists to prevent.
    # 2026-10-25 tag-unification (NOT in the original brief's own
    # enumeration — found during fresh verification and included here
    # under the brief's own stated rule "every agent except the 3
    # excluded ones"; flagged explicitly in this pass's own report).
    # Unlike RICH_ALERT_AGENT/BREACH_AGENT (also tag="agent", correctly
    # EXCLUDED from this unification), this agent's own producer
    # (`_emit_unrouted_self_alert` below) is a log-tag event-agent
    # producer like every other one in this file — it writes NOTHING to
    # an AgentEvent DB row, so tagging it "alert" cannot double-count a
    # cycle-agent firing the way it would for those two. The reserved
    # `alert_event=_UNROUTED_ALERT_EVENT` guard in `_looks_alert_shaped()`
    # keys on `alert_event`, not on this tag, so the recursion guard is
    # unaffected by this change.
    "conditions": {"log": {"tag": "alert", "min_level": "WARNING",
                           "where": {"alert_event": "unrouted_alert"}}},
    # 2026-10 routing-tree plan (Step 4 / Task B) — was a hand-duplicated
    # literal of `alert_routing.CATCH_ALL_CHANNELS`, kept in sync only by
    # a test asserting byte-for-byte equality. Now a DEEP copy (fresh
    # dicts, not just a fresh outer list) built directly from that
    # constant at import time, so the two can never silently drift
    # apart again. Deliberately still NOT a live reference and NOT
    # routed through `alert_routing.resolve_channels()` — this agent's
    # own `events` must keep dispatching unconditionally regardless of
    # `priority`/tier plumbing (it has none), and `CATCH_ALL_CHANNELS`
    # carries `gate: False` on every entry (bypasses capability-enabled
    # checks) specifically because it is the last-resort backstop; a
    # future per-slug/tier rule change to `alert_routing.py` must not be
    # able to accidentally mutate this agent's stored content via a
    # shared list/dict reference.
    "events": [dict(ch) for ch in alert_routing.CATCH_ALL_CHANNELS],
    "actions": [{"type": "render", "render": "generic_notice"}],
}

MARKET_STATUS_ALERT_AGENT = {
    "slug": "market-status-alert",
    "name": "Market status",
    "description": "Renders the daily 05:35 IST NSE/MCX open-or-closed "
                    "status report sent by the send_market_status action.",
    # 2026-11-03 fix (operator: "audit all the alerts and make sure
    # every one of them is generated by alert agent... driven by tags,
    # info levels, and messages in the logs") — new, dedicated agent;
    # `_action_live_send_market_status` used to send Telegram/ntfy
    # directly, bypassing the log+event-agent pipeline entirely. A new
    # slug, not a reuse of the pre-existing "market-status-report"
    # BUILTIN_AGENTS schedule placeholder (agent_engine.py) — that row
    # is `kind` cycle/threshold-shaped (a schedule-only sentinel, see
    # CLAUDE.md's "Kind classification" entry) and exists purely for
    # the /agents page's fire_at_time display + pause toggle; it is
    # never evaluated by `run_cycle()` for this report (see its own
    # comment). Reusing its slug here would be two different seeding
    # mechanisms writing the same Agent row under two different `kind`
    # values — this agent is a completely separate row.
    "conditions": {"log": {"tag": "alert", "min_level": "INFO",
                           "where": {"alert_event": "market_status"}}},
    "priority": "info",
    # 2026-11-05 simplification (operator: "move market status onto the
    # static events config now that it no longer needs content-
    # conditional routing") — `events` used to be deliberately omitted
    # here, with the real channel list carried per-record via
    # `_render_market_status`'s `out[4]` (the SAME mechanism BREACH_AGENT
    # needs, because a breach's channel set genuinely varies per firing
    # by severity/account). Market status never had that kind of
    # per-firing variability — its only reason for the dynamic path was
    # a telegram-always/ntfy-if-open decision that the 2026-11-04
    # channel-routing audit already removed (`_action_live_send_market_
    # status` now sends the SAME fixed set — log, telegram, email — every
    # day, open or closed). Moving it back to a plain static `events`
    # list closes the exact gap that caused the false "unrouted
    # alertable record" self-alert (see `_send_channel`'s own fix above):
    # the per-record dynamic path never baked `log_agent_slug` the way
    # the static path's `_dispatch_agent()` resolution does.
    #
    # 2026-12-03 (operator: "market open and close alerts should not
    # reach email") — lost its `email` entry (SEED_VERSION 14 -> 15, so
    # this reaches an already-seeded, operator-unmodified prod/dev row —
    # see `SEED_VERSION`'s own comment and `seed_action()`'s docstring).
    "events": [
        {"channel": "log",      "enabled": True},
        {"channel": "telegram", "enabled": True},
    ],
    "actions": [{"type": "render", "render": "market_status"}],
}

# RETIRED 2026-11 (channel-authoring retirement — the `notify=[...]`
# action param it rendered has no replacement, see `actions.py`'s
# former "Part B" block and `routes/agents.py:_age_validate_action_
# entries`'s rejection of a `notify` key). Kept defined, NOT deleted —
# `_RETIRED_SLUGS` below still needs its slug to deactivate any
# already-seeded row on next startup (same deactivate-never-delete
# convention as the 2026-10-25 alert-channel collapse). Deliberately
# NOT added to `_COLLAPSED_DETECTOR_SPECS` — that tuple feeds
# `_build_alert_event_dispatch_table()`, which would wire
# `action_notify` into the 3 generic channel agents via a per-slug
# override this slug no longer has; its mechanism is retired outright,
# not folded into the channel-agent collapse. Removed from
# `SEEDED_AGENTS` below, so `seed_event_agents()`'s insert/update loop
# never touches it again.
ACTION_NOTIFY_AGENT = {
    "slug": "action-notify-alert",
    "name": "Agent action notify",
    "description": "RETIRED — used to render a DO-clause action's own "
                    "declared notify=[...] channels. That action param "
                    "has been removed with no replacement.",
    "conditions": {"log": {"tag": "alert", "min_level": "INFO",
                           "where": {"alert_event": "action_notify"}}},
    "priority": "info",
    # Inert post-retirement — never seeded, never dispatched (this dict
    # is kept only so `_RETIRED_SLUGS`/`_NOTIFY_ACTION_RETIRED_SLUGS` can
    # reference its own `slug` instead of a bare string literal). The
    # renderer it used to name, `"action_notify"`, is unregistered
    # (`_render_action_notify` is deleted); `[]` here makes that
    # explicit rather than pointing at a dangling renderer name a future
    # reader might assume still exists.
    "actions": [],
}

ORDER_CANCELLED_AGENT = {
    "slug": "order-cancelled-alert",
    "name": "Order cancelled",
    "description": "Renders a postback CANCELLED alert that isn't "
                    "chase's own routine cancel-and-replace re-quote.",
    # 2026-11-03 fix (Wave 3, final wave, of the alert-agent audit —
    # operator: "audit all the alerts and make sure every one of them
    # is generated by alert agent... driven by tags") — new, dedicated
    # agent; `orders.py:_opp_send_cancel_alert` used to call
    # send_ntfy_alert directly, bypassing the log+event-agent pipeline.
    "conditions": {"log": {"tag": "alert", "min_level": "WARNING",
                           "where": {"alert_event": "order_cancelled"}}},
    "priority": "high",
    # `events` deliberately omitted — this agent's channel list comes
    # from `alert_routing._PER_SLUG_OVERRIDES["order-cancelled-alert"]`
    # (2026-11 channel-authoring retirement — this used to be a
    # per-record `extra['action_required']` binary gate ONLY, with the
    # base channel list carried via a dynamic `out[4]` override in
    # `_render_order_cancelled`; that renderer is now a plain
    # passthrough and the base list lives in `alert_routing.py` like
    # every other migrated agent's). The `action_required` binary gate
    # (always True here — the chase-requote case never reaches this
    # agent at all, filtered out at the producer before any log record
    # is written) still applies generically on top, via
    # `_dispatch_record_channels`.
    "actions": [{"type": "render", "render": "order_cancelled"}],
}

AGENT_CLOSE_HOLD_ALERT_AGENT = {
    "slug": "agent-close-hold-alert",
    "name": "Agent close held",
    "description": "Renders a newly-staged AGENT_CLOSE hold — a "
                    "require_release agent's close_position staged for "
                    "operator review instead of placed live.",
    # 2026-11 channel-authoring retirement — new, dedicated agent;
    # `actions_live.py:_al_send_agent_close_hold_alert` used to embed
    # its own hardcoded `[telegram, ntfy]` channel list in `extra`,
    # dispatched through the (now-retired) generic `ACTION_NOTIFY_AGENT`
    # above via its `_render_action_notify`. `events` deliberately
    # omitted — this agent's channel list comes from
    # `alert_routing._PER_SLUG_OVERRIDES["agent-close-hold-alert"]`.
    "conditions": {"log": {"tag": "alert", "min_level": "WARNING",
                           "where": {"alert_event": "agent_close_hold"}}},
    "priority": "high",
    "actions": [{"type": "render", "render": "agent_close_hold"}],
}

GTT_ORPHAN_CANCELLED_AGENT = {
    "slug": "gtt-orphan-cancelled-alert",
    "name": "GTT orphan cancelled",
    "description": "Notifies that an outstanding TP/SL GTT was "
                    "auto-cancelled because its position was already "
                    "closed through another order.",
    # Notifies on an auto-cancelled orphan GTT; telegram-only by design
    # ("nothing to act on for ntfy").
    #
    # 2026-11-19 — folded into `_COLLAPSED_DETECTOR_SPECS` below (no
    # longer a standalone seeded row in `SEEDED_AGENTS`). Its real
    # channel (telegram-only — "nothing to act on for ntfy") is unchanged,
    # still carried via `alert_routing._PER_SLUG_OVERRIDES["gtt-orphan-
    # cancelled-alert"]`, which `_build_alert_event_dispatch_table()`
    # reads the same way it reads every other collapsed spec's override.
    "conditions": {"log": {"tag": "alert", "min_level": "INFO",
                           "where": {"alert_event": "gtt_orphan_cancelled"}}},
    "priority": "info",
    "actions": [{"type": "render", "render": "generic_notice"}],
}

DRAFT_SWEEP_AGENT = {
    "slug": "draft-sweep-alert",
    "name": "Draft sweep",
    "description": "Notifies how many stale draft orders were cleared "
                    "by the 08:00 IST market-open sweep.",
    # 2026-11 alert-agent audit fix — `background.py:_ds_tick_draft_
    # sweep()` used to call `alert_utils._send_telegram_info()`
    # directly, bypassing this file's log-then-dispatch pipeline
    # entirely (no agent, no routing). Standalone dedicated agent — its
    # real channel is `telegram_info` only (matching the old direct
    # call's own channel), which the 3 generic channel agents' own
    # `only_channel` filter (exact match against "telegram"/"ntfy"/
    # "email") cannot route to. NOT folded into `_COLLAPSED_DETECTOR_
    # SPECS` for that structural reason — same as `visitor-report-alert`/
    # `deploy-sync-alert`/`market-summary` staying dedicated (2026-11-19
    # fold's own block comment, above `_COLLAPSED_DETECTOR_SPECS`).
    "conditions": {"log": {"tag": "alert", "min_level": "INFO",
                           "where": {"alert_event": "draft_sweep"}}},
    "priority": "info",
    "actions": [{"type": "render", "render": "generic_notice"}],
}

BROKER_LOGIN_BLOCKED_AGENT = {
    "slug": "broker-login-blocked-alert",
    "name": "Broker login blocked",
    "description": "A broker account's login cooloff escalated to its "
                    "worst tier — reached max cooloff without a "
                    "successful login. Fires once per account per "
                    "escalation episode, not per retry.",
    # Producer: `backend/brokers/connections.py:
    # _attempt_login_with_cooloff()`, which sets `self_alerted=True` —
    # see `_error_agent_self_alerted()`'s own docstring for why that
    # prevents a double-fire through `ERROR_AGENT`'s catch-all, and
    # `_render_broker_login_blocked`'s own docstring for why this uses a
    # dedicated renderer rather than `generic_notice`. Deactivating this
    # agent silences the alert entirely — same accepted tradeoff
    # `app_message.py` already has.
    "conditions": {"log": {"tag": "alert", "min_level": "WARNING",
                           "where": {"alert_event": "broker_login_blocked"}}},
    "priority": "critical",
    # `events` deliberately omitted — channel list comes from
    # `alert_routing._PER_SLUG_OVERRIDES["broker-login-blocked-alert"]`
    # (telegram + ntfy + email, all `gate: False` — same convention as
    # `order-failure-alert`: this fires rarely, once per account per
    # worst-tier cooloff escalation, and is serious by construction, so
    # it must reach every channel regardless of capability-enabled
    # toggles). `action_required=True` on the producer's log record ALSO
    # forces the binary ntfy/email gates (`_apply_action_required_ntfy_
    # gate`/`_apply_action_required_email_gate`) as belt-and-suspenders
    # on top of the explicit channel list above — harmless overlap, not
    # a conflict: both paths converge on the same three channels.
    "actions": [{"type": "render", "render": "broker_login_blocked"}],
}

PNL_RECONCILIATION_AGENT = {
    "slug": "pnl-reconciliation-alert",
    "name": "P&L reconciliation disagreement",
    "description": "A Kite Console P&L backfill/sync run found at least "
                    "one (account, symbol root, expiry) group where the "
                    "broker-authoritative CSV figure disagrees with "
                    "daily_book's own realized P&L beyond tolerance. A "
                    "data-quality finding, not a trading-risk alert.",
    # Producer: `scripts/kite_console_pnl_sync.py:
    # alert_pnl_reconciliation_disagreement()`, logged through that
    # script's own module logger (standalone, short-lived process — see
    # that function's own docstring for why that's safe) at WARNING,
    # never ERROR+ — a WARNING is never auto-tagged "error" by
    # `tags_for()`, so it can never double-fire through ERROR_AGENT's
    # `min_level="ERROR"` catch-all. Fires AT MOST once per
    # backfill/sync run (one summary record covering every disagreeing
    # group that run found), only when at least one group's status is
    # "disagree" — a "missing"/"match" group is never alert-worthy on
    # its own and never reaches this condition. Standalone dedicated
    # agent (same shape as DRAFT_SWEEP_AGENT/BROKER_LOGIN_BLOCKED_AGENT)
    # rather than folded into the 3 generic channel agents — its real
    # channel is `telegram_info` only (an FYI data-quality finding, not
    # action-required), which the generic channel agents' `only_channel`
    # exact-match filter cannot route to.
    "conditions": {"log": {"tag": "alert", "min_level": "WARNING",
                           "where": {"alert_event": "pnl_reconciliation_disagreement"}}},
    "priority": "medium",
    # `events` deliberately omitted — channel list comes from
    # `alert_routing._PER_SLUG_OVERRIDES["pnl-reconciliation-alert"]`
    # (telegram_info only — FYI, not action-required).
    "actions": [{"type": "render", "render": "generic_notice"}],
}

CHASE_LOCK_EVICTED_AGENT = {
    "slug": "chase-lock-evicted-alert",
    "name": "Chase lock evicted",
    "description": "chase_order()'s own per-(account, exchange, symbol) "
                    "position lock expired its 1800s TTL and was lazily "
                    "evicted on the next mint — routine internal "
                    "housekeeping, fully self-resolving. No operator "
                    "action is implied; log-only.",
    # 2026-11-28 live incident — all 22 `unrouted_alert` catch-all fires
    # in the prior 14 days of prod `agent_events`/`log_events` were this
    # IDENTICAL message (`chase.py:_get_chase_position_lock`), paging
    # Telegram+ntfy on every eviction because the producer carried no
    # `alert_event` at all. Producer now tags `["chase", "alert"]` (see
    # `chase.py`'s own comment on that log call) and sets
    # `alert_event="chase_lock_evicted"` — this spec gives
    # `_record_matches_any_agent()` something real to match, which is
    # what stops the record from reaching `_emit_unrouted_self_alert()`
    # in the first place (routing alone, with no matching condition
    # anywhere, would NOT have been enough — see
    # `event_agents.py`'s own module docstring / `_run_unrouted_catch_
    # all()`). NOT a standalone `SEEDED_AGENTS` entry: folded straight
    # into `_COLLAPSED_DETECTOR_SPECS` below, because its real channel
    # list is a plain empty `[]` (see `alert_routing._PER_SLUG_
    # OVERRIDES["chase-lock-evicted-alert"]`'s own comment) — unlike
    # `draft-sweep-alert`/`broker-login-blocked-alert`/`pnl-
    # reconciliation-alert` just above (each pinned to `telegram_info`,
    # a channel the 3 generic channel agents' `only_channel` exact-
    # match filter cannot route to), an EMPTY channel list is exactly
    # what that filter already produces correctly for any channel key,
    # so there is no structural reason this needs its own dedicated
    # agent.
    "conditions": {"log": {"tag": "alert", "min_level": "WARNING",
                           "where": {"alert_event": "chase_lock_evicted"}}},
    "priority": "low",
    "actions": [{"type": "render", "render": "generic_notice"}],
}
