"""Execution-mode route request/response schemas (msgspec).

Extracted verbatim from the routes facade (no behaviour change); the facade re-exports every name.
"""
from __future__ import annotations
import msgspec


class ModeSessionInfo(msgspec.Struct):
    """Sprint 22a — one row of `GET /api/admin/execution/sessions`'s
    history list. Mirrors a `ModeSession` DB row plus the two counts a
    consumer needs without a second round-trip."""
    id: int
    mode: str
    owner: "str | None"
    started_at: str
    ended_at: "str | None"
    end_reason: "str | None"
    order_count: int
    event_count: int
    # Sprint 22b — additive/defaulted so no existing caller breaks. Lets
    # the frontend decide whether a row's "Replay" button is enabled
    # without guessing from `mode` alone (paper/shadow never have
    # `start_params`, but a pre-Sprint-22b sim/replay row doesn't either).
    # Deliberately never the params payload itself — `custom_positions`/
    # `accounts` can carry raw account codes, and this list endpoint has
    # no reason to ship that over the wire for a row the operator hasn't
    # asked to replay yet.
    has_start_params: bool = False
    # Sprint 29 — `ModeSession.summary` verbatim (the end-of-run P&L
    # summary `compute_session_summary()` already computes and stamps
    # onto the row at session-close time, Sprint 27/28, now carrying a
    # downsampled `equity_curve` key too). Exposed as ONE dict field
    # rather than flattened into several `ModeSessionInfo` fields,
    # because a detail/chart view needs several of its keys together at
    # once, and a single field absorbs a future shape change to
    # `compute_session_summary()`'s own return dict with zero schema
    # churn here. `None` for a session still open, for paper/shadow (no
    # run to summarize), and for any pre-Sprint-27 row — never a crash,
    # never a required field.
    summary: "dict | None" = None


class ModeSessionListResponse(msgspec.Struct):
    sessions: list[ModeSessionInfo]


class SessionReplayRequest(msgspec.Struct):
    """Sprint 22b — body of `POST /sessions/{id}/replay`. Mirrors
    `ExecutionModeRequest.force` / `SimStartRequest.force` /
    `ReplayStartRequest.force`: admin/designated-only (`_FORCE_ROLES`)
    takeover of another operator's currently-active session, sent
    explicitly rather than inferred, same one-shot-override convention
    as every other `force` field in this effort."""
    force: bool = False


class SessionInfo(msgspec.Struct):
    """Sprint 15 — who currently holds the system-wide non-live session,
    surfaced on `GET /mode` so the navbar can render an ownership banner.
    Mirrors the subset of `current_mode_session()`'s dict shape the UI
    actually needs; deliberately omits `owner_role`/`boot_id` to keep the
    wire payload minimal."""
    mode: str
    owner: "str | None"
    started_at: "str | None"


class ExecutionModeResponse(msgspec.Struct):
    mode: str                 # current effective mode
    branch: str               # raw deploy_branch value
    allowed_modes: list[str]  # branch-filtered list
    # Sprint 4 (D1) — surfaces the raw kill-switch flag alongside the
    # resolved `mode` so a caller can distinguish "halted because the
    # switch is on" from every other way `mode` can read `halt` in a
    # future sprint. Defaults False so existing callers that construct
    # this struct positionally/by-keyword without the field (none exist
    # outside this module today, but this is additive either way) don't
    # break.
    halt_live_trading: bool = False
    # Sprint 15 (D3 follow-on) — who holds the system-wide non-live
    # session right now, or None when free. Additive/defaulted so no
    # existing caller breaks. Populated on GET; POST deliberately leaves
    # this None (the navbar re-reads via GET after a successful switch —
    # see `set_mode`'s own docstring for why POST doesn't also pay for
    # the extra read).
    session: "SessionInfo | None" = None
    # Iteration 3 — true iff the caller's resolved role is `designated`,
    # i.e. the ONE role `_can_toggle_live_lock()` allows to lock (HALT)
    # or unlock (LIVE) live trading. Mirrors the EXACT SAME role check
    # `set_mode()` enforces (`_sm_require_live_lock_role()`) — this is
    # not a second, independent check; it's the one source of truth the
    # frontend gates its interactive HALT/LIVE controls on, so a
    # non-designated caller (including `admin`) never sees a control
    # that would just 403 when clicked. Populated on both GET and POST
    # (POST reflects the role that just attempted the switch — since a
    # non-designated live/halt attempt never reaches the POST success
    # path at all, this is always accurate there too).
    can_toggle_live_lock: bool = False


class ExecutionModeRequest(msgspec.Struct):
    mode: str
    # Sprint 15 — admin/designated-only (`_FORCE_ROLES`, widened
    # audit-1/F3/P2-2) override to take over the system-wide session
    # lock from whoever currently holds it (paper/shadow via the
    # navbar, and now `idle`/`sim`/`replay`'s own release-path gates —
    # see `ensure_session_release_allowed()`/`_ensure_opposite_driver_
    # release_allowed()`). Mirrors `SimStartRequest.force`/
    # `ReplayStartRequest.force` from Sprint 14. Ignored (treated as a
    # normal conflict) for any caller whose resolved role isn't in
    # `_FORCE_ROLES` — see `acquire_mode_session()`'s own force+role
    # check.
    force: bool = False
