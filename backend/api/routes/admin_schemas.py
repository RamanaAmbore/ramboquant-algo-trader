"""Admin route request/response schemas (msgspec).

Extracted verbatim from the routes facade (no behaviour change); the facade re-exports every name.
"""
from typing import Optional
import msgspec


class PnlRangeResponse(msgspec.Struct):
    from_date: str
    to_date: str
    segment: str
    kind: str
    by_segment: list[dict]    # [{segment, total_pnl, day_pnl, n_rows}]
    by_account: list[dict]    # [{account, segment, kind, total_pnl, day_pnl, n_rows}]
    by_symbol:  list[dict]    # [{symbol, segment, total_pnl, day_pnl, n_rows}] top-50
    daily_series: list[dict]  # [{date, total_pnl, day_pnl, pct_change_from_start}]
    summary: dict             # {total_pnl, day_pnl, n_dates, n_accounts}
    start_capital: float | None = None  # sum |qty*avg_cost| on from_date; None if no rows


class PnlCsvUploadResponse(msgspec.Struct):
    inserted: int
    updated: int
    skipped: int
    sample: list[dict]


class PnlBenchmarkSeries(msgspec.Struct):
    symbol: str
    name: str
    closes: list[dict]   # [{date, close, pct_change_from_start}]


class PnlBenchmarkResponse(msgspec.Struct):
    from_date: str
    to_date: str
    series: list[PnlBenchmarkSeries]


class SnapshotRequest(msgspec.Struct):
    date: str  # ISO format: YYYY-MM-DD or 'today'
    market_open: Optional[bool] = None  # override market-open flag; None = auto-detect via is_market_open()


class SnapshotResponse(msgspec.Struct):
    accounts: list[str]
    holdings_rows: int
    positions_rows: int
    trades_rows: int
    errors: list[str]


class EmailPartnersRequest(msgspec.Struct):
    """Body for POST /api/admin/email-partners.

    recipients — either a list of usernames OR one preset string:
      'all-partners'   → active users with role in (partner, designated) AND share_pct > 0
      'all-designated' → active users with role='designated'
      'all'            → every active user that has an email address
    subject — max 200 chars.
    body    — plain text, max 50 000 chars. NOT logged (PII risk).
    """
    recipients: list[str] | str
    subject: str
    body: str


class ExecRequest(msgspec.Struct):
    command: str


class ExecResponse(msgspec.Struct):
    stdout: str
    stderr: str
    returncode: int


class LogsResponse(msgspec.Struct):
    lines: list[str]
    path: str


class UserInfo(msgspec.Struct):
    id: int
    account_id: str
    username: str
    role: str
    display_name: str
    email: str | None = None
    phone: str | None = None
    pan: str | None = None
    date_of_birth: str | None = None
    kyc_verified: bool = False
    address_line1: str | None = None
    address_line2: str | None = None
    city: str | None = None
    state: str | None = None
    pincode: str | None = None
    contribution: float = 0.0
    contribution_date: str | None = None
    share_pct: float = 0.0
    bank_name: str | None = None
    bank_account: str | None = None
    bank_ifsc: str | None = None
    nominee_name: str | None = None
    nominee_relation: str | None = None
    nominee_phone: str | None = None
    is_approved: bool = False
    is_active: bool = True
    receive_alerts: bool = False
    email_verified: bool = False
    suspended_at: str | None = None
    terminated_at: str | None = None
    join_date: str | None = None
    notes: str | None = None
    # RBAC scoping (slice 5). Surfaced so /admin/users can render +
    # edit the multi-selects. Empty lists are the safe default —
    # admin/risk/ops/observer/demo ignore them anyway, trader treats
    # empty as "no accounts assigned yet".
    assigned_accounts:   list[str] = []
    assigned_strategies: list[int] = []
    compliance_designated: bool = False


class UsersResponse(msgspec.Struct):
    users: list[UserInfo]


class CreateUserRequest(msgspec.Struct):
    username: str
    password: str
    display_name: str
    email: str = ""
    phone: str = ""
    role: str = "partner"
    contribution: float = 0.0
    share_pct: float = 0.0
    is_approved: bool = True
    receive_alerts: bool = False


class UpdateUserRequest(msgspec.Struct):
    display_name: str | None = None
    role: str | None = None
    receive_alerts: bool | None = None
    email_verified: bool | None = None
    email: str | None = None
    phone: str | None = None
    pan: str | None = None
    date_of_birth: str | None = None
    kyc_verified: bool | None = None
    address_line1: str | None = None
    address_line2: str | None = None
    city: str | None = None
    state: str | None = None
    pincode: str | None = None
    contribution: float | None = None
    contribution_date: str | None = None
    share_pct: float | None = None
    bank_name: str | None = None
    bank_account: str | None = None
    bank_ifsc: str | None = None
    nominee_name: str | None = None
    nominee_relation: str | None = None
    nominee_phone: str | None = None
    join_date: str | None = None
    notes: str | None = None
    # RBAC scoping (slice 5). Designated-only via the allowlist in
    # update_user. List shape: assigned_accounts = broker-account
    # codes (["ZG0790", "DH3747"]), assigned_strategies = strategy
    # row ids ([42, 51]). Empty list = no explicit scope; role's
    # default policy decides whether that means ALL or NONE
    # (trader → none, all others → all).
    assigned_accounts:   list[str] | None = None
    assigned_strategies: list[int] | None = None
    # Compliance officer designation (orthogonal to role).
    compliance_designated: bool | None = None


class GlobalSwitchesRequest(msgspec.Struct):
    """PATCH /api/admin/global-switches body. Fields are optional —
    only the ones supplied are read/written; omitted ones are left
    untouched. None applied + no genuine value change ⇒ no audit row.

    Sprint 6 (D1, OD-4 — "keep `paper_trading_mode` for dev and add a
    separate `halt_live_trading` for prod, each refused on the wrong
    branch", the plan's recommended option) — `paper_trading_mode` is
    now DEV-ONLY (`_resolve_mode()`'s prod branch no longer reads
    `execution.paper_trading_mode` at all; see `actions.py`) and
    `halt_live_trading` is PROD-ONLY. Supplying the wrong one for the
    current branch is refused with 400 BEFORE any write, same as a
    wrong-branch `/api/admin/execution/mode` target 403s.
    """
    # Dev's master kill-switch. True forces EVERY live-routed agent/
    # order into paper mode on dev (the column `_resolve_mode()`'s DEV
    # branch would read if it ever varied by it — today dev routes
    # every broker action to paper unconditionally regardless of this
    # flag's value; this switch's real effect is the navbar/`set_mode`
    # paper-vs-idle distinction and `/api/live/status`'s informational
    # field). Setting True also clears execution.shadow_mode (mirrors
    # /api/admin/execution/mode's own paper-target semantics — paper
    # and shadow are mutually exclusive). Refused with 400 on prod.
    #
    # Audit-1/F4 — `paper_trading_mode` writes the SAME `execution.
    # paper_trading_mode`/`execution.shadow_mode` flags a navbar
    # `paper`/`shadow` pick would, but with no `acquire_mode_session()`
    # call of its own — a second writer that could otherwise silently
    # flip a currently-OWNED shadow session's effective dispatch mode
    # out from under its owner. Gated via `execution.
    # ensure_session_release_allowed()` whenever this field would
    # actually change anything (see `update_global_switches`'s own
    # docstring) — `force` below is the SAME admin/designated-only
    # override `/api/admin/execution/mode` already uses, reused rather
    # than a second, independently-invented gate.
    paper_trading_mode: bool | None = None
    # Audit-1/F4 — admin/designated-only override to take the ownership
    # gate above past a session held by someone else. Mirrors
    # `ExecutionModeRequest.force`. Ignored (treated as a normal
    # conflict) for any caller whose resolved role isn't admin or
    # designated.
    force: bool = False
    # Prod's kill switch (Sprint 4/6, D1) — `execution.halt_live_trading`.
    # True forces every `trade_mode='live'` agent action on prod to
    # resolve to "halt" (logged, no broker call, no AlgoOrder row — see
    # `actions._resolve_mode()`). Refused with 400 on dev (halt has no
    # dev meaning at all — dev's `_resolve_mode()` never reads it).
    halt_live_trading: bool | None = None
    # Default trade_mode ('paper' or 'live') a newly-created agent with
    # no explicit trade_mode inherits at creation time (see
    # agents.py:_age_resolve_trade_mode). Does NOT retroactively change
    # any existing agent's already-frozen trade_mode.
    default_agent_trade_mode: str | None = None
    # Expiry-close hold gate (order_hold_gate.py). NOTE THE INVERSION:
    # the underlying storage key is `hold.expiry_close_released` (True =
    # released/not held). This field is named for operator readability —
    # expiry_close_hold_enabled=True means closes ARE held, which maps to
    # hold.expiry_close_released=False. See _gs_collect_hold_changes().
    expiry_close_hold_enabled: bool | None = None
    # `template_exit_hold_enabled` removed (Bracket/Template-GTT
    # removal, T3.6, 2026-11) — `order_hold_gate.py:template_exit_held()`,
    # the one function that ever read the underlying
    # `hold.template_exit_released` setting, was removed in T3.1.
    #
    # `expiry_close_lead_minutes_mcx`/`expiry_close_lead_minutes_nfo`
    # removed (2026-11-24, audit finding #17) — their one reader,
    # `order_hold_gate.py:cutoff_for()`, had zero live callers and was
    # removed in the same commit. These two fields moved a value
    # nothing downstream ever read — a misleading control surface,
    # exactly during the moment an operator would reach for it.


class GlobalSwitchesResponse(msgspec.Struct):
    paper_trading_mode: bool
    default_agent_trade_mode: str
    expiry_close_hold_enabled: bool
    # Sprint 6 (D1, OD-4) — prod's kill switch, always returned (reads
    # `False` on dev, where the row is never written).
    halt_live_trading: bool = False
