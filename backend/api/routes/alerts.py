"""
Alert history endpoint.

GET /api/admin/alerts/history — recent agent_events with agent name and
                                structured summary, newest-first.

Also merges in `LogEvent` rows tagged `"alert"` (2026-10) — the
`kind='event'` log-tag agent pipeline (`event_agents.py`'s
`dispatch()`/`_dispatch_agent`) delivers Telegram/ntfy/email directly
and writes NOTHING to any DB table, so before this merge those alerts
(order-failure, fill, chase-cancel, partial-gtt, template-attach,
gtt-not-accepted, order-correction, mcp-ping) were invisible in this
endpoint and the Alerts tab that reads it. `rich_alert`/`breach` log
records are deliberately NOT tagged `"alert"` — both already have a
real originating cycle-agent firing recorded as an `AgentEvent` row, so
tagging them here would double the same firing in the merged response.

Admin-only. No demo access.
"""

import json
from datetime import datetime, timedelta, timezone
from typing import Optional

import msgspec
from litestar import Controller, get
from litestar.exceptions import HTTPException
from sqlalchemy import case, func, select

from backend.api.auth_guard import admin_guard
from backend.api.database import async_session
from backend.api.models import Agent, AgentEvent, LogEvent
from backend.shared.helpers.date_time_utils import format_dual_tz
from backend.shared.helpers.ramboq_logger import get_logger

logger = get_logger(__name__)

_VALID_EVENT_TYPES = {"triggered", "action_success", "action_failed", "cooldown"}

# ── Sprint 18 (D5) — AgentEvent.mode filter, shared with routes/agents.py ──
#
# `"all"` is the one sentinel that bypasses the filter entirely, never a
# real persisted value (`AgentEvent.mode` never stores the literal string
# "all" — see `events._log_event()`'s own normalization). "noop" is
# deliberately NOT a member: a non-broker/alert-only agent's resolved
# "noop" mode is normalized to "live" at the `_log_event()` persistence
# boundary, so it is never a value this filter needs to match against.
VALID_ALERT_MODES = frozenset({
    "live", "paper", "shadow", "sim", "replay", "halt", "all",
})


def resolve_effective_mode(mode: Optional[str], sim_mode: Optional[bool]) -> str:
    """Resolve the one effective mode filter value from the two overlapping
    query params `alert_history`/`get_recent_events` accept.

    Precedence: an explicit `mode` always wins (callers passing BOTH are
    assumed to mean the newer, more specific param). Otherwise, for
    back-compat with every caller written before this column existed:
    `sim_mode=True` maps to `"sim"`; anything else (including `sim_mode`
    omitted/`None`, or explicitly `False`) maps to `"live"` — the exact
    default both endpoints already documented before Sprint 18.
    """
    if mode is not None:
        return mode
    if sim_mode is True:
        return "sim"
    return "live"


def agent_event_mode_filter_expr(agent_event_model=None):
    """SQLAlchemy column expression resolving `AgentEvent`'s EFFECTIVE
    mode for the SQL `WHERE` filter — shared by `routes/alerts.py` and
    `routes/agents.py` so the two endpoints can never drift on how a
    NULL `mode` (a pre-Sprint-18 row, or any row whose caller had
    neither a resolved mode nor sim_mode/replay_mode to offer — see
    `events._log_event()`'s own docstring) resolves: `sim_mode=True` ->
    `"sim"`, else `"live"` — never a guess for a value this table has
    no way to recover.

    `agent_event_model` defaults to THIS module's own `AgentEvent`
    binding (the real `backend.api.models.AgentEvent`). A caller in a
    DIFFERENT module (`routes/agents.py`) must pass ITS OWN module-level
    `AgentEvent` name explicitly, never rely on this default — a test
    that monkeypatches `routes.agents.AgentEvent` to a hand-rolled sqlite
    stand-in (a SEPARATE mapped class sharing the same `__tablename__`)
    would otherwise get a column expression built against the REAL
    model while the surrounding `select(AgentEvent)` query uses the
    patched one — two distinct mapped classes for one table name,
    producing a cartesian-product self-join ("ambiguous column name")
    at execution time. Confirmed via
    `test_agents_recent_events_manual_filter.py`.
    """
    model = agent_event_model if agent_event_model is not None else AgentEvent
    return func.coalesce(
        model.mode,
        case((model.sim_mode.is_(True), "sim"), else_="live"),
    )

# `event_type` literal for a LogEvent-sourced row — distinguishes it
# from the four real AgentEvent lifecycle values above; never matched
# against `_VALID_EVENT_TYPES` since the LogEvent branch is skipped
# whenever an `event_type` filter is active (see `alert_history`).
_LOG_ALERT_EVENT_TYPE = "log_alert"

# `AlertEvent.agent_id` is a non-optional int (the AgentEvent FK) — a
# LogEvent-sourced row has no real Agent row to point at, so this
# reserved sentinel (0, never a real autoincrement id) fills the field
# rather than lying about an agent that doesn't exist.
_LOG_ALERT_AGENT_ID_SENTINEL = 0


# ---------------------------------------------------------------------------
# Schemas
# ---------------------------------------------------------------------------

class AlertEvent(msgspec.Struct):
    id: int
    agent_id: int
    agent_name: str
    event_type: str
    triggered_at: str   # dual-tz formatted via format_dual_tz()
    conditions_summary: str  # human-readable matched-condition summary
    channels_sent: list[str]  # e.g. ["telegram", "email", "websocket"]
    sim_mode: bool
    detail: str         # truncated to 240 chars
    # New, LogEvent-only fields (2026-11 audit fix) — defaulted so the
    # AgentEvent branch (which has no `tags` column and resolves its
    # `agent_name` from a real `Agent` row, not `resolve_source()`)
    # needs no change at all. `tags` — the raw `LogEvent.tags` array,
    # for a future Alerts-tab filter/badge. `source_name` — the real
    # process name when `agent_name` above was resolved via
    # `resolve_source()`'s "Source: ..." branch, `None` otherwise
    # (including for every AgentEvent-sourced row).
    tags: list[str] = msgspec.field(default_factory=list)
    source_name: "Optional[str]" = None


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def _conditions_summary(event: AgentEvent) -> str:
    """
    Extract a human-readable condition summary from the AgentEvent row.

    `trigger_condition` is a free-text string written by the agent engine
    at fire time (e.g. "pnl <= -50000 @ ZG#### (matched)"). Return it
    verbatim when present; fall back to the event_type if the column is
    empty (older rows predating the column).
    """
    raw = (event.trigger_condition or "").strip()
    if raw:
        return raw[:200]
    return event.event_type


def _channels_from_detail(event: AgentEvent) -> list[str]:
    """
    Derive notification channels from the event detail field.

    The agent engine writes detail strings that reference the delivery
    path (e.g. "[telegram] sent", "[email] sent"). Parse them out.
    When the detail is JSON, look for a 'channels' key written by
    action_success events. Falls back to an empty list — channels are
    best-effort metadata; the event is valid without them.
    """
    detail_raw = (event.detail or "").strip()
    if not detail_raw:
        return []

    # Try JSON first — action_success events from newer engine versions
    # may carry a structured payload with an explicit 'channels' list.
    try:
        parsed = json.loads(detail_raw)
        if isinstance(parsed, dict) and "channels" in parsed:
            raw_channels = parsed["channels"]
            if isinstance(raw_channels, list):
                return [str(c) for c in raw_channels]
    except (json.JSONDecodeError, ValueError):
        pass

    # Fallback: scan the text for known channel names.
    channels: list[str] = []
    lower = detail_raw.lower()
    for ch in ("telegram", "email", "websocket", "log"):
        if ch in lower:
            channels.append(ch)
    return channels


def _truncate(text: Optional[str], limit: int = 240) -> str:
    if not text:
        return ""
    if len(text) > limit:
        return text[:limit] + "…"
    return text


def _build_history_stmt(
    effective_mode: str,
    effective_limit: int,
    since_dt: Optional[datetime],
    agent_id: Optional[int],
    agent_slug: Optional[str],
    event_type: Optional[str],
):
    """Construct the SQLAlchemy select statement for alert_history queries.

    `effective_mode` (2026-12-05, Sprint 18, D5) — the already-resolved
    mode filter value (`resolve_effective_mode()`'s output), replacing
    the old bare `sim_mode: bool` param. `"all"` bypasses the filter
    entirely (no `WHERE` clause on mode at all) — every other value is
    matched against `agent_event_mode_filter_expr()`'s coalesced
    resolution, never the raw `AgentEvent.sim_mode` column alone.
    """
    stmt = (
        select(AgentEvent, Agent)
        .join(Agent, AgentEvent.agent_id == Agent.id)
        .order_by(AgentEvent.timestamp.desc())
        .limit(effective_limit)
    )
    if effective_mode != "all":
        stmt = stmt.where(agent_event_mode_filter_expr(AgentEvent) == effective_mode)
    if since_dt is not None:
        stmt = stmt.where(AgentEvent.timestamp >= since_dt)
    if agent_id is not None:
        stmt = stmt.where(AgentEvent.agent_id == agent_id)
    elif agent_slug:
        stmt = stmt.where(Agent.slug == agent_slug)
    if event_type:
        stmt = stmt.where(AgentEvent.event_type == event_type)
    return stmt


# ---------------------------------------------------------------------------
# LogEvent ("alert"-tagged) merge — the log-tag event-agent pipeline
# ---------------------------------------------------------------------------

def _build_log_alert_stmt(effective_limit: int, since_dt: Optional[datetime]):
    """Select statement for `LogEvent` rows tagged `"alert"`.

    `sim_mode` is NOT filtered in SQL — it lives inside the JSONB
    `extra` column (`extra->>'sim_mode'`), not a dedicated column the
    way `AgentEvent.sim_mode` is, so it is checked in Python after
    fetch (see `alert_history`). Same `since_dt`/`effective_limit`
    bounds as the AgentEvent query above, independently applied —
    both lists are merged and re-truncated to `effective_limit` after
    sorting by their real timestamps."""
    stmt = (
        select(LogEvent)
        .where(LogEvent.tags.overlap(["alert"]))
        .order_by(LogEvent.ts.desc())
        .limit(effective_limit)
    )
    if since_dt is not None:
        stmt = stmt.where(LogEvent.ts >= since_dt)
    return stmt


def _log_event_bare_mode(extra: dict) -> str:
    """Classify one LogEvent-sourced row's execution mode from its own
    `extra` booleans (2026-12-05, Sprint 18, D5) — `replay_mode` checked
    BEFORE `sim_mode` (the same precedence `_resolve_mode()`/`dispatch()`'s
    own `sim_tag` already use), `"live"` otherwise.

    This is the `alert_history()` merge branch's half of the D5 fix: a
    LogEvent-sourced row (order-failure, fill, chase-cancel, …) has no
    real `AgentEvent`/`Agent` row behind it and no `mode` column at all
    — only whatever `_emit_breach_record()`/`dispatch_payload()` stamped
    into its own `extra` dict. Before this fix, the merge checked ONLY
    `extra.get("sim_mode")`, so a replay-fired record (written with
    `sim_mode=False`, same as a genuine live one) silently showed up in
    the default `mode="live"` view — the exact "replay coerced to live"
    bug D5 names, just on this sibling data source instead of
    `AgentEvent`.

    Deliberately NEVER parses the display-only bracket `mode_tag`
    string some records also carry (`"[PAPER]"`, `"[SHADOW]"`, …): a
    LogEvent-sourced row can never truthfully BE paper/shadow/halt (no
    broker-action resolution happens for one of these producers), so
    those three values simply never match a LogEvent row — only
    `"live"`, `"sim"`, `"replay"` or the `"all"` bypass can.
    """
    if extra.get("replay_mode"):
        return "replay"
    if extra.get("sim_mode"):
        return "sim"
    return "live"


def _log_event_agent_label(logger_name: Optional[str]) -> str:
    """Best-effort `agent_name` for a LogEvent-sourced row carrying NO
    identity info at all (see `_log_event_to_alert`) — there is no real
    Agent row behind a log-tag alert, so this is the last dotted segment
    of the producing logger's name (e.g. "chase" for
    `backend.api.algo.chase`), matching `log_store.py:tags_for()`'s own
    logger-name fallback convention. Falls back to the literal "system"
    when even that's empty (defensive; every real logger name is
    non-empty in practice)."""
    name = (logger_name or "").rsplit(".", 1)[-1]
    return name or "system"


def _log_event_has_identity(extra: dict) -> bool:
    """True when `extra` carries enough for `resolve_source()` to
    compute a real (non-fabricated) identity — a `source_type` +
    `source_name` pair, or an `agent_id`/`agent_name` KEY (checked via
    presence, not truthiness — a bare `None` value for either still
    means "explicitly manual", per `resolve_source()`'s own contract;
    see docs/reference/alerts.md's "Alert identity SSOT" entry). `False` means
    "genuinely unknown" — the record predates this convention entirely
    (e.g. a bare `logger.error(...)` with no `source_type`/`agent_id`
    at all) — and must fall back to the logger-name label rather than
    let `resolve_source()` fabricate "manual" for it."""
    return bool(
        (extra.get("source_type") and extra.get("source_name"))
        or "agent_id" in extra
        or "agent_name" in extra
    )


def _log_event_to_alert(event: LogEvent) -> AlertEvent:
    """Map one `LogEvent` row into the same `AlertEvent` struct the
    AgentEvent query returns, so `LogPanel.svelte`'s Alerts tab needs no
    frontend change at all — it already consumes whatever AlertEvent-
    shaped rows this endpoint returns, by field name.

    2026-11 audit fix — this used to derive `agent_name` from the last
    dotted segment of the producing logger's name unconditionally, so
    every row logged through `_DISPATCH_LOGGER` (whose logger name is
    `backend.api.algo.events` — order_failure, summary, order_cancelled,
    agent_close_hold, market_status, draft_sweep, app_message, …) showed
    the generic label "events" instead of its real identity. Now calls
    the shared `resolve_source()` (the one SSOT every other alert
    renderer uses) whenever the record actually carries identity info,
    and only falls back to the logger-name label when it genuinely
    doesn't — never fabricating "manual" for a record that simply
    predates this convention (`_log_event_has_identity`'s own contract).
    """
    extra = event.extra or {}
    source_name: Optional[str] = None
    if _log_event_has_identity(extra):
        from backend.shared.helpers.alert_utils import resolve_source
        label_word, label_sentence, process_tag, _action_tag = resolve_source(extra)
        agent_name = label_sentence
        if label_word == "Source":
            source_name = process_tag
    else:
        agent_name = _log_event_agent_label(event.logger)
    return AlertEvent(
        id=-event.id,
        agent_id=_LOG_ALERT_AGENT_ID_SENTINEL,
        agent_name=agent_name,
        event_type=_LOG_ALERT_EVENT_TYPE,
        triggered_at=format_dual_tz(event.ts),
        conditions_summary=_truncate(event.message, 200),
        channels_sent=[],
        sim_mode=bool(extra.get("sim_mode", False)),
        detail=_truncate(event.message),
        tags=list(event.tags or []),
        source_name=source_name,
    )


# ---------------------------------------------------------------------------
# Controller
# ---------------------------------------------------------------------------

class AlertsController(Controller):
    path = "/api/admin/alerts"
    guards = [admin_guard]

    @get("/history")
    async def alert_history(
        self,
        limit: int = 100,
        agent_id: Optional[int] = None,
        agent_slug: Optional[str] = None,
        since_minutes: int = 1440,
        event_type: Optional[str] = None,
        sim_mode: Optional[bool] = None,
        mode: Optional[str] = None,
    ) -> list[AlertEvent]:
        """
        Return recent agent_events ordered newest-first.

        Query params:
          limit          — max rows returned (capped at 1000).
          agent_id       — filter to a specific agent by id.
          agent_slug     — filter to a specific agent by slug. If both
                           agent_id and agent_slug are provided, agent_id
                           wins (more specific).
          since_minutes  — look-back window in minutes, default 1440 (24h).
                           Pass 0 (or any value < 1) to disable the time
                           filter entirely (return everything).
          event_type     — one of triggered/action_success/action_failed/cooldown
                           (omit for all types).
          mode           — (2026-12-05, Sprint 18, D5) one of
                           live/paper/shadow/sim/replay/halt/all. An
                           explicit `mode` always wins over `sim_mode`
                           below. Omitted (the default) falls back to
                           `sim_mode` for back-compat — see
                           `resolve_effective_mode()`.
          sim_mode       — BACK-COMPAT ALIAS, pre-dates `mode`. Omitted
                           or False (default) means "live" unless
                           `mode` is also passed; True means "sim".
                           Prefer `mode` for anything beyond live/sim.

        Also merges in `LogEvent` rows tagged `"alert"` (2026-10) — see
        the module docstring. Skipped entirely when `agent_id`,
        `agent_slug`, or `event_type` is set: a LogEvent-sourced row has
        no real Agent FK to filter by, and an agent-scoped or
        event_type-scoped view must not fill with unrelated rows.
        """
        if event_type and event_type not in _VALID_EVENT_TYPES:
            raise HTTPException(
                status_code=422,
                detail=f"event_type must be one of {sorted(_VALID_EVENT_TYPES)} or omitted",
            )
        if mode is not None and mode not in VALID_ALERT_MODES:
            raise HTTPException(
                status_code=422,
                detail=f"mode must be one of {sorted(VALID_ALERT_MODES)} or omitted",
            )
        effective_mode = resolve_effective_mode(mode, sim_mode)

        effective_limit = max(1, min(int(limit), 1000))
        # since_minutes <= 0 disables the time filter entirely (the "All"
        # period option in the UI sends since_minutes=0 to mean no bound).
        apply_time_filter = since_minutes is not None and since_minutes > 0
        since_dt = (
            datetime.now(tz=timezone.utc) - timedelta(minutes=int(since_minutes))
            if apply_time_filter else None
        )

        try:
            async with async_session() as session:
                stmt = _build_history_stmt(
                    effective_mode, effective_limit, since_dt,
                    agent_id, agent_slug, event_type,
                )
                rows = (await session.execute(stmt)).all()
        except Exception as exc:
            logger.error(f"AlertsController.alert_history DB error: {exc}")
            raise HTTPException(status_code=500, detail="Failed to query alert history")

        # (real_ts, AlertEvent) pairs — sorted/truncated by the REAL
        # underlying timestamp below, never the already dual-tz-formatted
        # `triggered_at` display string.
        items: list[tuple[datetime, AlertEvent]] = []
        for event, agent in rows:
            items.append((event.timestamp, AlertEvent(
                id=event.id,
                agent_id=event.agent_id,
                agent_name=agent.name,
                event_type=event.event_type,
                triggered_at=format_dual_tz(event.timestamp),
                conditions_summary=_conditions_summary(event),
                channels_sent=_channels_from_detail(event),
                sim_mode=event.sim_mode,
                detail=_truncate(event.detail),
            )))

        if agent_id is None and agent_slug is None and event_type is None:
            try:
                async with async_session() as session:
                    log_stmt = _build_log_alert_stmt(effective_limit, since_dt)
                    log_rows = (await session.execute(log_stmt)).scalars().all()
            except Exception as exc:
                logger.error(f"AlertsController.alert_history LogEvent query failed: {exc}")
                log_rows = []
            for log_event in log_rows:
                extra = log_event.extra or {}
                # Sprint 18 (D5) fix — this used to compare only
                # `extra.get("sim_mode")` against the old bare `sim_mode`
                # param, so a replay-fired LogEvent row (written with
                # `sim_mode=False`, same as a genuine live one) silently
                # passed the default live filter. Now classified via
                # `_log_event_bare_mode()` (replay > sim > live — see
                # its own docstring) against the SAME `effective_mode`
                # the AgentEvent query above uses. `"all"` bypasses this
                # check entirely, same as the AgentEvent branch.
                if effective_mode != "all" and _log_event_bare_mode(extra) != effective_mode:
                    continue
                items.append((log_event.ts, _log_event_to_alert(log_event)))

        items.sort(key=lambda pair: pair[0], reverse=True)
        return [alert for _, alert in items[:effective_limit]]
