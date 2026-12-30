"""
Admin-only endpoints.

GET  /api/admin/logs               — tail the app log file (last N lines)
POST /api/admin/exec               — run a shell command and return output
                                      (designated-only — raw shell is
                                      firm-owner-only by nature, see
                                      guards=[designated_guard] below)
GET  /api/admin/users              — list all users (no password hashes)
DELETE /api/admin/users/{username}  — deactivate a user
GET  /api/admin/pnl/range          — date-range P&L breakdown
POST /api/admin/pnl/upload-csv     — backfill daily_book from Kite Console CSV

Most routes require admin JWT via admin_guard (controller default); a few
narrow ones (noted above/below) are tightened to designated_guard.
"""

import io
import os
import asyncio
from datetime import date as dt_date
from pathlib import Path
from typing import Any, Optional

import msgspec
from litestar import Controller, Request, delete, get, patch, post, put
from litestar.datastructures import UploadFile
from litestar.enums import RequestEncodingType
from litestar.exceptions import HTTPException
from backend.api.helpers.http_errors import internal_http_error
from litestar.params import Body
from sqlalchemy import select, text

from backend.api.auth_guard import admin_guard, designated_guard
from backend.api.database import async_session
from backend.api.models import AdminEmailEvent, User
from backend.api.rbac import cap_guard
from backend.shared.helpers.alert_utils import refresh_alert_recipients
from backend.shared.helpers.ramboq_logger import get_logger
from backend.shared.helpers.utils import config

logger = get_logger(__name__)

# Extracted helpers — re-exported so every name still resolves from this module.
from backend.api.routes.admin_global_switches import (  # noqa: F401
    _gs_collect_bool_hold_changes,
    _gs_collect_hold_changes,
    _gs_collect_paper_trading_mode_change,
    _gs_reject_wrong_branch_fields,
    _gs_snapshot,
)


# Extracted helpers — re-exported so every name still resolves from this module.
from backend.api.routes.admin_pnl_helpers import (  # noqa: F401
    BENCHMARK_TOKENS,
    _PNL_COL,
    _TS_ALIASES,
    _admin_benchmark_date_strs,
    _admin_benchmark_parse_window,
    _admin_build_close_series,
    _admin_pnl_sample_rows,
    _benchmark_cache_key,
    _build_pnl_upsert_row,
    _csv_col_val,
    _csv_float,
    _decode_csv_bytes,
    _extract_upload_fields,
    _pnl_build_where, _PNL_SOURCE_SQL,
    _pnl_safe_float,
    _resolve_upload_date,
    _validate_csv_headers,
)


# Extracted helpers — re-exported so every name still resolves from this module.
from backend.api.routes.admin_user_fields import (  # noqa: F401
    _INTERNAL_ROLES,
    _SKIP,
    _UPDATABLE_FIELDS,
    _admin_apply_scalar_coercions,
    _admin_build_user_row,
    _admin_check_admin_role,
    _admin_coerce_field_value,
    _admin_resolve_create_role,
    _apply_user_field_updates,
    _coerce_assigned_accounts,
    _coerce_assigned_strategies,
    _coerce_date_str,
    _maybe_bump_token_and_auto_verify,
    _validate_designated_only_field,
    _validate_email_verified_field,
    _validate_role_field,
)


# Extracted helpers — re-exported so every name still resolves from this module.
from backend.api.routes.admin_schemas import (  # noqa: F401
    CreateUserRequest,
    EmailPartnersRequest,
    ExecRequest,
    ExecResponse,
    GlobalSwitchesRequest,
    GlobalSwitchesResponse,
    LogsResponse,
    PnlBenchmarkResponse,
    PnlBenchmarkSeries,
    PnlCsvUploadResponse,
    PnlRangeResponse,
    SnapshotRequest,
    SnapshotResponse,
    UpdateUserRequest,
    UserInfo,
    UsersResponse,
)


_LOG_PREFIX = os.environ.get("RAMBOQ_LOG_PREFIX", "")
_raw_path = Path(config.get("file_log_file", ".log/log_file"))
_LOG_FILE = _raw_path.with_name(_LOG_PREFIX + _raw_path.name)
# conn_service writes its own log alongside the api log under the
# fixed `conn_` prefix (set in webhook/ramboq_conn.service). The
# /api/admin/logs/conn endpoint tails this so the operator can see
# KiteTicker, watchdog and rebuild_from_db lines without ssh'ing.
#
# Conn_service ALWAYS runs out of /opt/ramboq (prod path), even when
# requests originate from the dev API at /opt/ramboq_dev — both
# instances share the same UDS, and there's only one conn_service
# process per host. Resolve the conn log absolutely so dev's tail
# command doesn't look at /opt/ramboq_dev/.log (which conn_service
# never writes to).
_CONN_LOG_FILE_RAW = _raw_path.with_name("conn_" + _raw_path.name)
_CONN_LOG_FALLBACKS = (
    Path("/opt/ramboq") / _CONN_LOG_FILE_RAW,
    Path.cwd() / _CONN_LOG_FILE_RAW,
)


def _resolve_log() -> Path:
    return _LOG_FILE if _LOG_FILE.is_absolute() else Path.cwd() / _LOG_FILE


def _resolve_conn_log() -> Path:
    """Resolve the conn_service log file path. Prefer the prod-host
    absolute path so the dev API can still display the shared conn
    log; fall back to CWD-relative for local development."""
    for candidate in _CONN_LOG_FALLBACKS:
        if candidate.exists():
            return candidate
    # Nothing exists — return the prod path so the error message
    # below shows the most useful "where it WOULD have been" location.
    return _CONN_LOG_FALLBACKS[0]


async def _tail_log_response(log_path: Path, n: int) -> "LogsResponse":
    """Async tail of a log file. asyncio.create_subprocess_exec instead
    of the blocking subprocess.run so the event loop keeps responding
    while tail runs (single browser polling System / Conn at 3s would
    otherwise stall every other route for the tail duration)."""
    try:
        proc = await asyncio.create_subprocess_exec(
            "tail", f"-{min(n, 2000)}", str(log_path),
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.DEVNULL,
        )
        try:
            stdout, _ = await asyncio.wait_for(proc.communicate(), timeout=10)
        except asyncio.TimeoutError:
            proc.kill()
            await proc.wait()
            raise HTTPException(status_code=504, detail="tail timed out")
        return LogsResponse(
            lines=stdout.decode("utf-8", errors="replace").splitlines(),
            path=str(log_path),
        )
    except HTTPException:
        raise
    except Exception as e:
        raise internal_http_error(e, context="admin")


# ---------------------------------------------------------------------------
# pnl_range helpers
# ---------------------------------------------------------------------------


async def _pnl_fetch_aggregates(
    session: Any,
    pnl_where: str,
    params: dict,
) -> tuple[list, list, list]:
    """Run by_segment / by_account / by_symbol queries; return three row-lists."""
    f = _pnl_safe_float

    seg_rows = (await session.execute(text(f"""
        SELECT segment, SUM(end_pnl), SUM(day_pnl), COUNT(*)
        FROM {_PNL_SOURCE_SQL} WHERE {pnl_where}
        GROUP BY segment ORDER BY segment
    """), params)).fetchall()
    by_segment = [
        {"segment": r[0], "total_pnl": f(r[1]), "day_pnl": f(r[2]), "n_rows": int(r[3])}
        for r in seg_rows
    ]

    acct_rows = (await session.execute(text(f"""
        SELECT account, segment, kind,
               SUM(end_pnl), SUM(day_pnl), COUNT(*)
        FROM {_PNL_SOURCE_SQL} WHERE {pnl_where}
        GROUP BY account, segment, kind ORDER BY account, segment, kind
    """), params)).fetchall()
    by_account = [
        {"account": r[0], "segment": r[1], "kind": r[2],
         "total_pnl": f(r[3]), "day_pnl": f(r[4]), "n_rows": int(r[5])}
        for r in acct_rows
    ]

    sym_rows = (await session.execute(text(f"""
        SELECT symbol, segment, SUM(end_pnl), SUM(day_pnl), COUNT(*)
        FROM {_PNL_SOURCE_SQL} WHERE {pnl_where}
        GROUP BY symbol, segment
        ORDER BY ABS(SUM(end_pnl)) DESC LIMIT 50
    """), params)).fetchall()
    by_symbol = [
        {"symbol": r[0], "segment": r[1],
         "total_pnl": f(r[2]), "day_pnl": f(r[3]), "n_rows": int(r[4])}
        for r in sym_rows
    ]

    return by_segment, by_account, by_symbol


async def _pnl_fetch_daily_series(
    session: Any,
    pnl_where: str,
    seg_filter: str,
    kind_filter: str,
    params: dict,
) -> tuple[list[dict], float | None]:
    """Fetch daily rows + start_capital; return (daily_series, start_capital)."""
    f = _pnl_safe_float

    daily_rows = (await session.execute(text(f"""
        SELECT date, SUM(total_pnl), SUM(day_pnl)
        FROM daily_book WHERE {pnl_where}
        GROUP BY date ORDER BY date
    """), params)).fetchall()

    cap_seg_clause  = " AND segment = :segment" if seg_filter  != "all" else ""
    cap_kind_clause = " AND kind = :kind"        if kind_filter != "all" else ""
    cap_kind_base   = " AND kind IN ('holdings','positions')"
    cap_row = (await session.execute(text(f"""
        SELECT SUM(ABS(COALESCE(qty, 0) * COALESCE(avg_cost, 0)))
        FROM daily_book
        WHERE date = :d_from {cap_kind_base} {cap_seg_clause} {cap_kind_clause}
    """), params)).fetchone()
    raw_cap = cap_row[0] if cap_row else None
    start_capital: float | None = float(raw_cap) if raw_cap is not None else None

    daily_series: list[dict] = []
    cum: float = 0.0
    for r in daily_rows:
        day_pnl_val = f(r[2])
        cum += day_pnl_val
        pct: float | None = (
            round((cum / start_capital) * 100, 4)
            if start_capital and start_capital > 0
            else None
        )
        daily_series.append({
            "date":                  str(r[0]),
            "total_pnl":             f(r[1]),
            "day_pnl":               day_pnl_val,
            "pct_change_from_start": pct,
        })

    return daily_series, start_capital


async def _pnl_fetch_summary(
    session: Any,
    pnl_where: str,
    params: dict,
) -> dict:
    """Fetch summary totals row."""
    f = _pnl_safe_float
    summ = (await session.execute(text(f"""
        SELECT SUM(end_pnl), SUM(day_pnl),
               COUNT(DISTINCT date), COUNT(DISTINCT account)
        FROM {_PNL_SOURCE_SQL} WHERE {pnl_where}
    """), params)).fetchone()
    return {
        "total_pnl":  f(summ[0]) if summ else 0.0,
        "day_pnl":    f(summ[1]) if summ else 0.0,
        "n_dates":    int(summ[2]) if summ and summ[2] else 0,
        "n_accounts": int(summ[3]) if summ and summ[3] else 0,
    }


# ---------------------------------------------------------------------------
# email_partners helpers
# ---------------------------------------------------------------------------

async def _email_partners_validate(data: Any) -> tuple[str, str]:
    """Validate subject + body; return (subject, body) or raise HTTPException."""
    subject = (data.subject or "").strip()
    if not subject:
        raise HTTPException(status_code=422, detail="subject is required")
    if len(subject) > 200:
        raise HTTPException(status_code=422, detail="subject exceeds 200 chars")
    body = (data.body or "").strip()
    if not body:
        raise HTTPException(status_code=422, detail="body is required")
    if len(body) > 50_000:
        raise HTTPException(status_code=422, detail="body exceeds 50 000 chars")
    return subject, body


async def _email_partners_resolve_recipients(data: Any, session: Any) -> list:
    """Resolve the recipients field to a list of User rows."""
    preset = data.recipients if isinstance(data.recipients, str) else None

    if preset == "all-partners":
        res = await session.execute(
            select(User).where(
                User.is_active == True,
                User.role.in_(("partner", "designated")),
                User.share_pct > 0,
                User.email.isnot(None),
            )
        )
        return res.scalars().all()

    if preset == "all-designated":
        res = await session.execute(
            select(User).where(
                User.is_active == True,
                User.role == "designated",
                User.email.isnot(None),
            )
        )
        return res.scalars().all()

    if preset == "all":
        res = await session.execute(
            select(User).where(User.is_active == True, User.email.isnot(None))
        )
        return res.scalars().all()

    if isinstance(data.recipients, list):
        if not data.recipients:
            raise HTTPException(status_code=422, detail="recipients list is empty")
        if any("@" in r for r in data.recipients):
            res = await session.execute(
                select(User).where(
                    User.email.in_(data.recipients), User.is_active == True,
                )
            )
        else:
            res = await session.execute(
                select(User).where(
                    User.username.in_(data.recipients), User.is_active == True,
                )
            )
        return res.scalars().all()

    raise HTTPException(
        status_code=422,
        detail="recipients must be a list of usernames or one of: "
               "'all-partners', 'all-designated', 'all'",
    )


async def _email_partners_send(
    candidates: list,
    subject: str,
    body: str,
) -> tuple[int, list[dict], list[str]]:
    """Send to each candidate; return (sent_count, failures, recipient_usernames)."""
    import asyncio as _asyncio
    from backend.shared.helpers.mail_utils import send_email

    failures: list[dict] = []
    sent_count = 0
    recipient_usernames: list[str] = []

    for user in candidates:
        if not user.email:
            failures.append({"recipient": user.username, "error": "no email on file"})
            continue
        recipient_usernames.append(user.username)
        display = user.display_name or user.username
        html_body = (
            "<div style='font-family:sans-serif;font-size:14px;line-height:1.6'>"
            + body.replace("\n", "<br>")
            + "</div>"
        )
        ok, msg = send_email(display, user.email, subject, html_body)
        if ok:
            sent_count += 1
        else:
            failures.append({"recipient": user.username, "error": str(msg)[:200]})
        await _asyncio.sleep(0.1)

    return sent_count, failures, recipient_usernames


# ---------------------------------------------------------------------------
# update_user helpers
# ---------------------------------------------------------------------------


def _admin_fetch_benchmark_series(
    symbol: str,
    from_str: str,
    to_str: str,
    d_from: object,
    d_to: object,
) -> "PnlBenchmarkSeries":
    """Sync: fetch one benchmark series from the historical broker.

    Checks _BENCHMARK_CACHE first; populates it on a cache miss.
    Returns an empty-closes series on any fetch error.
    """
    cache_key = _benchmark_cache_key(symbol, from_str, to_str)
    if cache_key in _BENCHMARK_CACHE:
        closes = _BENCHMARK_CACHE[cache_key]
        return PnlBenchmarkSeries(symbol=symbol, name=symbol, closes=closes)

    _, token = BENCHMARK_TOKENS[symbol]
    try:
        from backend.brokers.registry import get_historical_brokers
        broker = get_historical_brokers()[0]
        raw = broker.historical_data(token, d_from, d_to, "day") or []
    except Exception as exc:
        from backend.shared.helpers.ramboq_logger import get_logger as _gl
        _gl(__name__).warning(f"pnl_benchmarks: {symbol} fetch failed: {exc}")
        return PnlBenchmarkSeries(symbol=symbol, name=symbol, closes=[])

    if not raw:
        return PnlBenchmarkSeries(symbol=symbol, name=symbol, closes=[])

    base_close = float(raw[0].get("close") or raw[0].get("close_price") or 0)
    closes = _admin_build_close_series(raw, base_close)
    _BENCHMARK_CACHE[cache_key] = closes
    return PnlBenchmarkSeries(symbol=symbol, name=symbol, closes=closes)


# ---------------------------------------------------------------------------
# pnl_upload_csv helpers
# ---------------------------------------------------------------------------


async def _execute_pnl_upsert(
    rows: list[dict],
    target: "dt_date",
    account_val: str,
) -> "tuple[int, int]":
    """UPSERT *rows* into daily_book; return (inserted, updated)."""
    from backend.api.algo.daily_snapshot import _UPSERT_SQL, tag_prev_close_source
    tag_prev_close_source(rows)
    async with async_session() as session:
        pre_count_res = await session.execute(
            text(
                "SELECT COUNT(*) FROM daily_book "
                "WHERE date = :d AND account = :a AND kind = 'holdings'"
            ),
            {"d": target, "a": account_val},
        )
        pre_count = int(pre_count_res.scalar() or 0)
        await session.execute(_UPSERT_SQL, rows)
        await session.commit()

    inserted = max(0, len(rows) - pre_count)
    updated  = len(rows) - inserted
    return inserted, updated


# ---------------------------------------------------------------------------
# Schemas (msgspec)
# ---------------------------------------------------------------------------

# ---------------------------------------------------------------------------
# P&L range schemas
# ---------------------------------------------------------------------------


# ---------------------------------------------------------------------------
# Benchmark series schemas
# ---------------------------------------------------------------------------


# In-process daily cache: (symbol, from_date, to_date) → list[dict]
# Purged at midnight — keyed by today's date so stale entries auto-miss.
_BENCHMARK_CACHE: dict[tuple[str, str, str, str], list[dict]] = {}


async def _gs_enforce_paper_trading_ownership(
    pt_changes: list, payload: dict, force: bool,
) -> None:
    """`update_global_switches()` helper (audit-1/F4/P2-4) — gate the
    `paper_trading_mode` write through the SAME system-wide
    session-ownership check `/api/admin/execution/mode`'s `idle` target
    uses (`execution.ensure_session_release_allowed()`), so this PATCH
    can no longer silently flip a currently-OWNED shadow/paper
    session's effective dispatch mode out from under its owner with no
    `acquire_mode_session()` call of its own.

    Gated ONLY when `pt_changes` is non-empty — i.e. this PATCH would
    actually CHANGE `execution.paper_trading_mode`/`execution.
    shadow_mode`. A PATCH that merely echoes the already-current value
    (e.g. a full-form resend from a stale UI) changes nothing about
    dispatch and must never 409 against an unrelated session it was
    never going to touch.

    `force` mirrors `ExecutionModeRequest.force` — admin/designated
    only, enforced inside `ensure_session_release_allowed()` itself,
    not re-checked here.

    Raises `HTTPException(409)` (the SAME message shape `set_mode()`'s
    own `ModeSessionConflict` mapping uses) when the session is held by
    someone else without a valid force.
    """
    if not pt_changes:
        return
    from backend.api.routes.execution import (
        ModeSessionConflict, ensure_session_release_allowed,
    )
    try:
        await ensure_session_release_allowed(
            payload.get("sub"), payload.get("role"), force=force,
        )
    except ModeSessionConflict as e:
        raise HTTPException(
            status_code=409,
            detail=(f"{e.mode} session owned by {e.owner} since "
                    f"{e.started_at}; stop it or pass force=true "
                    f"(admin/designated)"),
        )


async def _gs_collect_halt_live_trading_change(
    data: "GlobalSwitchesRequest", get_bool_fresh,
) -> list[tuple[str, str, str, str]]:
    """`execution.halt_live_trading` change for PATCH
    /api/admin/global-switches. Read-through (`get_bool_fresh`, never
    the cached `get_bool`) for its own no-op detection — this is the
    kill switch: this system requires exactly one API worker process
    (`ramboq_api.service` runs `--workers 1`) to run correctly; a stale
    cache on a hypothetical sibling worker must never make this PATCH
    read the WRONG current value and silently treat a genuine flip as
    a no-op (see `get_bool_fresh`'s own docstring). That read-through's
    own safety does not extend system-wide — the background-task
    scheduler (no leader election), `chase.py`'s kill-store (in-process
    dict) and the circuit-breaker counters (per-process) are NOT safe
    under multi-worker, which remains unsupported without further work.
    Factored out of `update_global_switches` for the same CC-gate reason
    as `_gs_collect_hold_changes`."""
    out: list[tuple[str, str, str, str]] = []
    if data.halt_live_trading is None:
        return out
    new_bool = bool(data.halt_live_trading)
    new_val = "true" if new_bool else "false"
    old_val = "true" if await get_bool_fresh(
        "execution.halt_live_trading", False,
    ) else "false"
    if new_val != old_val:
        out.append(("execution.halt_live_trading", old_val, new_val, "bool"))
    return out


# ---------------------------------------------------------------------------
# Controller
# ---------------------------------------------------------------------------

class AdminController(Controller):
    path = "/api/admin"
    guards = [admin_guard]

    @get("/logs")
    async def get_logs(self, n: int = 200) -> LogsResponse:
        log_path = _resolve_log()
        if not log_path.exists():
            return LogsResponse(lines=["Log file not found"], path=str(log_path))
        return await _tail_log_response(log_path, n)

    @get("/logs/conn")
    async def get_conn_logs(self, n: int = 200) -> LogsResponse:
        """Tail conn_service's log file. Same shape as /logs, different
        source — ramboq_conn writes to .log/conn_log_file (RAMBOQ_LOG_
        PREFIX=conn_ in its systemd unit). Operators get KiteTicker
        boot, watchdog recovery and rebuild_from_db events without
        needing ssh."""
        log_path = _resolve_conn_log()
        if not log_path.exists():
            return LogsResponse(
                lines=[f"conn_service log not found at {log_path}"],
                path=str(log_path),
            )
        return await _tail_log_response(log_path, n)

    @post("/exec", guards=[designated_guard])
    async def exec_command(self, data: ExecRequest) -> ExecResponse:
        # Firm-owner-only (W2 RBAC fix, 2026-12): raw
        # asyncio.create_subprocess_shell() is unrestricted shell
        # execution in the repo root — a caller can read
        # backend/config/secrets.yaml (jwt_secret, broker credentials,
        # DB password) and forge a designated JWT directly. The
        # controller-level admin_guard (admits `admin` OR `designated`)
        # is too wide for this; rbac.py documents `admin` as
        # "operational support... No trading rights," which does not
        # extend to arbitrary shell access. Investigated 2026-12:
        # no live frontend caller exists today — the former Console
        # tab's raw shell passthrough was retired 2026-10-17 (see
        # ConsoleTab.svelte / consoleDispatch.js comments) and nothing
        # replaced it, so this override is a pure restriction with no
        # narrower admin-tier replacement needed.
        cmd = data.command.strip()
        if not cmd:
            raise HTTPException(status_code=422, detail="Empty command")
        # Async subprocess so a long-running operator command (build,
        # log scan) doesn't block other routes for 30s.
        proc = await asyncio.create_subprocess_shell(
            cmd, cwd=str(Path(__file__).parent.parent.parent),
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
        )
        try:
            stdout, stderr = await asyncio.wait_for(proc.communicate(), timeout=30)
        except asyncio.TimeoutError:
            proc.kill()
            await proc.wait()
            raise HTTPException(status_code=408, detail="Command timed out (30s)")
        out = stdout.decode("utf-8", errors="replace")
        err = stderr.decode("utf-8", errors="replace")
        logger.info(f"Admin exec: {cmd!r} → rc={proc.returncode}")
        return ExecResponse(
            stdout=out[-8000:] if len(out) > 8000 else out,
            stderr=err[-2000:] if len(err) > 2000 else err,
            returncode=proc.returncode or 0,
        )

    @get("/users")
    async def list_users(self) -> UsersResponse:
        # POLICY (reaffirmed 2026-05-24): both admin AND designated see
        # every user row, INCLUDING financial fields (share_pct,
        # contribution, contribution_date) and PII (email, phone, PAN,
        # aadhaar_last4, bank details, nominee). The role hierarchy
        # established with the user is:
        #   designated — top tier, full control
        #   admin      — employee / partner working FOR designated;
        #                needs partner-financial visibility for ops
        #   partner    — investor; sees own NAV slice only
        # The write gate (_check_action) restricts what each tier can
        # DO — share_pct / contribution / role mutations are
        # designated-only. Read access for admin to financials is
        # INTENTIONAL, not a privacy hole. If this changes in the
        # future, also tighten the controller guard to designated_guard.
        async with async_session() as session:
            result = await session.execute(select(User).order_by(User.id))
            users = result.scalars().all()
        def _to_info(u):
            return UserInfo(
                id=u.id, account_id=u.account_id, username=u.username, role=u.role,
                display_name=u.display_name, email=u.email, phone=u.phone,
                pan=u.pan, date_of_birth=str(u.date_of_birth) if u.date_of_birth else None,
                kyc_verified=u.kyc_verified,
                address_line1=u.address_line1, address_line2=u.address_line2,
                city=u.city, state=u.state, pincode=u.pincode,
                contribution=u.contribution,
                contribution_date=str(u.contribution_date) if u.contribution_date else None,
                share_pct=u.share_pct,
                bank_name=u.bank_name, bank_account=u.bank_account, bank_ifsc=u.bank_ifsc,
                nominee_name=u.nominee_name, nominee_relation=u.nominee_relation,
                nominee_phone=u.nominee_phone,
                is_approved=u.is_approved, is_active=u.is_active,
                receive_alerts=getattr(u, 'receive_alerts', False),
                email_verified=getattr(u, 'email_verified', False),
                suspended_at=u.suspended_at.isoformat() if getattr(u, 'suspended_at', None) else None,
                terminated_at=u.terminated_at.isoformat() if getattr(u, 'terminated_at', None) else None,
                join_date=str(u.join_date) if u.join_date else None, notes=u.notes,
                assigned_accounts=list(getattr(u, 'assigned_accounts', None) or []),
                assigned_strategies=list(getattr(u, 'assigned_strategies', None) or []),
                compliance_designated=bool(getattr(u, 'compliance_designated', False)),
            )
        return UsersResponse(users=[_to_info(u) for u in users])

    @post("/users")
    async def create_user(self, data: CreateUserRequest, request: Request) -> dict:
        """Admin creates a user (pre-approved). Share password via other channel.

        Capital fields (contribution, share_pct) and elevated role
        assignment (designated / trader / risk / admin) are
        designated-only. Operational admin can create partner rows
        (LP read-only) with share_pct=0 + contribution=0, but
        promoting them or seeding a stake requires designated.
        """
        from backend.api.routes.auth import hash_password
        from backend.shared.helpers.utils import validate_password_standard
        ok, msg = validate_password_standard(data.password)
        if not ok:
            raise HTTPException(status_code=422, detail=msg)
        actor_role = (getattr(request.state, "token_payload", None) or {}).get("role", "")
        is_designated = (actor_role == "designated")
        requested = (data.role or "partner").strip().lower()
        eff_role, _, _ = _admin_resolve_create_role(requested, is_designated)
        eff_contribution = data.contribution if is_designated else 0.0
        eff_share_pct    = data.share_pct    if is_designated else 0.0
        async with async_session() as session:
            existing = await session.execute(
                select(User).where(User.username == data.username)
            )
            if existing.scalar_one_or_none():
                raise HTTPException(status_code=409, detail="Username already exists")
            user = _admin_build_user_row(
                data, eff_role, eff_contribution, eff_share_pct,
                is_designated, hash_password(data.password),
            )
            session.add(user)
            await session.commit()
            new_user_id = user.id
        await refresh_alert_recipients()
        from backend.api.routes.watchlist import seed_default_watchlists_for_user
        try:
            await seed_default_watchlists_for_user(new_user_id)
        except Exception as exc:  # noqa: BLE001
            logger.warning(f"Admin: watchlist seed failed for {data.username!r}: {exc}")
        logger.info(f"Admin: created user {data.username!r} role={eff_role} (actor={actor_role})")
        return {"detail": f"User {data.username!r} created"}

    @put("/users/{username:str}/approve", status_code=200)
    async def approve_user(self, username: str, request: Request) -> dict:
        async with async_session() as session:
            result = await session.execute(
                select(User).where(User.username == username)
            )
            user = result.scalar_one_or_none()
            if not user:
                raise HTTPException(status_code=404, detail=f"User {username!r} not found")
            self._check_action(request, user, designated_only=True)
            user.is_approved = True
            # Any role promotion / explicit approval by designated/admin
            # counts as vetting — clear the email-verification gate so
            # trader/risk/admin accounts can log in immediately.
            if user.role in _INTERNAL_ROLES:
                user.email_verified = True
                # Bump token_version so any pre-approval JWT is invalidated;
                # jwt_guard's tv check forces re-issue on the next login.
                user.token_version = (user.token_version or 1) + 1
            await session.commit()
        await refresh_alert_recipients()
        logger.info(f"Admin: approved user {username!r}")
        return {"detail": f"User {username!r} approved"}

    @put("/users/{username:str}/reject", status_code=200)
    async def reject_user(self, username: str, request: Request) -> dict:
        async with async_session() as session:
            result = await session.execute(
                select(User).where(User.username == username)
            )
            user = result.scalar_one_or_none()
            if not user:
                raise HTTPException(status_code=404, detail=f"User {username!r} not found")
            self._check_action(request, user, designated_only=True)
            user.is_approved = False
            user.is_active = False
            await session.commit()
        await refresh_alert_recipients()
        logger.info(f"Admin: rejected user {username!r}")
        return {"detail": f"User {username!r} rejected"}

    @put("/users/{username:str}")
    async def update_user(self, username: str, data: UpdateUserRequest, request: Request) -> dict:
        async with async_session() as session:
            result = await session.execute(
                select(User).where(User.username == username)
            )
            user = result.scalar_one_or_none()
            if not user:
                raise HTTPException(status_code=404, detail=f"User {username!r} not found")
            # Admin can edit own profile + partner profiles. Field-level gates
            # in the helpers below still block admin from changing role or
            # flipping email_verified on a non-partner target.
            self._check_action(request, user, admin_self_ok=True, admin_partner_ok=True)
            # `role` changes are designated-only so an admin self-editing
            # cannot PATCH to 'designated' (self-elevation). Promote/Demote
            # between admin and designated has its own audited route.
            payload = getattr(request.state, "token_payload", {}) or {}
            actor_role = payload.get("role", "")
            allowed_role_change = (actor_role == "designated")
            # Snapshot prior role BEFORE the mutation loop.
            prior_role = user.role
            _apply_user_field_updates(user, data, allowed_role_change)
            _maybe_bump_token_and_auto_verify(user, data, allowed_role_change, prior_role)
            await session.commit()
        email_verified_after = user.email_verified
        await refresh_alert_recipients()
        logger.info(f"Admin: updated user {username!r}")
        return {"detail": f"User {username!r} updated", "email_verified": email_verified_after}

    @staticmethod
    def _check_action(
        request: Request,
        target: User,
        *,
        designated_only: bool = False,
        admin_partner_ok: bool = False,
        admin_self_ok: bool = False,
        block_self: bool = False,
    ) -> None:
        """Centralized permission gate. Flags pick the policy for each
        route — see the action matrix in the controller doc string.

        - designated_only=True  → only role='designated' can perform.
        - admin_partner_ok=True → admin can perform on partner targets.
        - admin_self_ok=True    → admin can perform on their own row.
        - block_self=True       → reject if target == actor (used for
                                  every destructive action so the actor
                                  can't lock themselves out).

        Designated bypasses every check except `block_self`. Admin gets
        through only when one of the admin_* flags lets it. Anyone else
        (shouldn't happen — admin_guard already filters partners) gets
        a blanket 403.
        """
        payload = getattr(request.state, "token_payload", {}) or {}
        role    = payload.get("role", "partner")
        actor   = payload.get("sub", "")
        is_self = (target.username == actor)

        if block_self and is_self:
            raise HTTPException(
                status_code=403,
                detail="Cannot perform this action on your own account",
            )

        if role == "designated":
            return  # designated does everything (subject to block_self above)

        if role == "admin":
            _admin_check_admin_role(
                designated_only, admin_self_ok, admin_partner_ok, is_self, target,
            )
            return

        raise HTTPException(status_code=403, detail="Permission denied")

    @put("/users/{username:str}/suspend", status_code=200)
    async def suspend_user(self, username: str, request: Request) -> dict:
        """Suspend a user — reversible. Sets suspended_at + bumps
        token_version so any live JWTs are invalidated. is_active stays
        True so the row remains addressable; login will reject with
        403 'Account suspended' until reinstated."""
        from datetime import datetime as _dt, timezone as _tz
        async with async_session() as session:
            result = await session.execute(select(User).where(User.username == username))
            user = result.scalar_one_or_none()
            if not user:
                raise HTTPException(status_code=404, detail=f"User {username!r} not found")
            self._check_action(request, user, admin_partner_ok=True, block_self=True)
            user.suspended_at = _dt.now(_tz.utc)
            user.token_version = (user.token_version or 1) + 1
            await session.commit()
        await refresh_alert_recipients()
        logger.info(f"Admin: suspended user {username!r}")
        return {"detail": f"User {username!r} suspended"}

    @put("/users/{username:str}/reinstate", status_code=200)
    async def reinstate_user(self, username: str, request: Request) -> dict:
        """Clear suspended_at — user can log in again. token_version
        already bumped at suspend time; any old JWTs stay invalid until
        the user requests a new one."""
        async with async_session() as session:
            result = await session.execute(select(User).where(User.username == username))
            user = result.scalar_one_or_none()
            if not user:
                raise HTTPException(status_code=404, detail=f"User {username!r} not found")
            self._check_action(request, user, admin_partner_ok=True)
            user.suspended_at = None
            await session.commit()
        await refresh_alert_recipients()
        logger.info(f"Admin: reinstated user {username!r}")
        return {"detail": f"User {username!r} reinstated"}

    @put("/users/{username:str}/terminate", status_code=200, guards=[designated_guard])
    async def terminate_user(self, username: str, request: Request) -> dict:
        """Terminal — sets terminated_at + is_active=False + bumps
        token_version. Distinct from reject: rejected users were never
        approved; terminated users were active and have been removed.
        Row is preserved for audit; admin must restore via DB to undo."""
        from datetime import datetime as _dt, timezone as _tz
        async with async_session() as session:
            result = await session.execute(select(User).where(User.username == username))
            user = result.scalar_one_or_none()
            if not user:
                raise HTTPException(status_code=404, detail=f"User {username!r} not found")
            if user.role == "designated":
                raise HTTPException(status_code=403, detail="Cannot terminate a designated-admin")
            self._check_action(request, user, designated_only=True, block_self=True)
            user.terminated_at = _dt.now(_tz.utc)
            user.is_active = False
            user.token_version = (user.token_version or 1) + 1
            await session.commit()
        await refresh_alert_recipients()
        logger.info(f"Admin: terminated user {username!r}")
        return {"detail": f"User {username!r} terminated"}

    @put("/users/{username:str}/toggle-designated", status_code=200, guards=[designated_guard])
    async def toggle_designated(self, username: str, data: dict, request: Request) -> dict:
        """Designated-admin only — flip a user's role between admin and
        designated. Promoting an admin to designated is a deliberate,
        audited action. Body: {designated: bool}.
        - True  → role = 'designated'
        - False → role = 'admin'  (caller cannot demote a partner this way)
        """
        make_designated = bool((data or {}).get("designated", False))
        async with async_session() as session:
            result = await session.execute(select(User).where(User.username == username))
            user = result.scalar_one_or_none()
            if not user:
                raise HTTPException(status_code=404, detail=f"User {username!r} not found")
            self._check_action(request, user, designated_only=True, block_self=True)
            if user.role == "partner":
                raise HTTPException(
                    status_code=400,
                    detail="Promote a partner to admin via the role field on /users/{u} first",
                )
            user.role = "designated" if make_designated else "admin"
            user.token_version = (user.token_version or 1) + 1
            await session.commit()
        await refresh_alert_recipients()
        logger.info(f"Admin: set role={user.role!r} on {username!r}")
        return {"detail": f"User {username!r} role = {user.role!r}"}

    @put("/users/{username:str}/reset-password", status_code=200)
    async def reset_password(self, username: str, data: dict, request: Request) -> dict:
        """Admin-issued password reset. Validates the new password
        against the standard, hashes with a fresh os.urandom salt,
        bumps token_version to invalidate every live JWT for the user.
        Body: {password: <new>}."""
        from backend.api.routes.auth import hash_password
        from backend.shared.helpers.utils import validate_password_standard
        new_pw = (data or {}).get("password") or ""
        ok, msg = validate_password_standard(new_pw)
        if not ok:
            raise HTTPException(status_code=422, detail=msg)
        async with async_session() as session:
            result = await session.execute(select(User).where(User.username == username))
            user = result.scalar_one_or_none()
            if not user:
                raise HTTPException(status_code=404, detail=f"User {username!r} not found")
            self._check_action(request, user, admin_partner_ok=True, block_self=True)
            user.password_hash = hash_password(new_pw)
            user.token_version = (user.token_version or 1) + 1
            # Force-change on next login. Admin-supplied passwords are
            # throwaway — the user picks their own on first sign-in,
            # which clears this flag via /api/auth/change-password.
            user.must_change_password = True
            await session.commit()
        # Audit log includes the actor so the operator can see who
        # initiated the reset, not just the target.
        actor = (getattr(request.state, "token_payload", {}) or {}).get("sub", "?")
        logger.info(
            f"Admin: password reset for {username!r} by {actor!r} "
            f"(must_change_password=True; target tv bumped to {user.token_version})"
        )
        return {"detail": f"Password reset for {username!r}; user must set their own on next login"}

    @post("/users/{username:str}/resend-verification", status_code=200)
    async def resend_verification(self, username: str, request: Request) -> dict:
        """Mint a fresh verify-email token for `username` and dispatch
        the email. Useful when a user lost the original link or the
        token expired (60-min TTL). Permission gate matches the rest:

          - designated → can resend for anyone
          - admin      → can resend only for partners
          - never on self (block_self prevents an admin re-issuing
            their own verify, which would be pointless anyway since
            admin/designated bypass the email-verify gate)
        """
        from datetime import datetime, timedelta, timezone
        import secrets as _s
        from backend.api.models import AuthToken
        from backend.api.routes.auth import (
            _send_verify_email, _VERIFY_TTL_MINUTES, _dispatch_async,
        )

        async with async_session() as session:
            result = await session.execute(select(User).where(User.username == username))
            user = result.scalar_one_or_none()
            if not user:
                raise HTTPException(status_code=404, detail=f"User {username!r} not found")
            self._check_action(request, user, admin_partner_ok=True, block_self=True)
            if not user.email:
                raise HTTPException(
                    status_code=422,
                    detail=f"User {username!r} has no email on file",
                )
            if user.email_verified:
                raise HTTPException(
                    status_code=409,
                    detail=f"User {username!r} is already verified",
                )
            tok = _s.token_hex(32)
            session.add(AuthToken(
                user_id=user.id, purpose="verify", token=tok,
                expires_at=datetime.now(timezone.utc) + timedelta(minutes=_VERIFY_TTL_MINUTES),
            ))
            await session.commit()
            email = user.email
            display_name = user.display_name
        _dispatch_async(_send_verify_email, display_name, email, tok)
        logger.info(f"Admin: verify email re-sent to {email} for {username!r}")
        return {"detail": f"Verification email sent to {email}"}

    # ------------------------------------------------------------------
    # P&L range endpoint
    # ------------------------------------------------------------------

    @get("/pnl/range")
    async def pnl_range(
        self,
        from_date: str | None = None,
        to_date:   str | None = None,
        segment:   str = "all",
        kind:      str = "all",
    ) -> PnlRangeResponse:
        """
        Date-range P&L breakdown from the daily_book table.

        Query params:
          from=YYYY-MM-DD   (default: today IST)
          to=YYYY-MM-DD     (default: today IST)
          segment=all|equity|commodity|currency|derivatives
          kind=all|holdings|positions

        Each daily_series row carries pct_change_from_start: cumulative
        day_pnl as a % of start_capital (sum of |qty*avg_cost| across
        holdings+positions rows on from_date).  Both fields are None when
        from_date has no daily_book rows (e.g. the date is a weekend or
        predates the snapshot history) — the frontend silently omits the
        portfolio line in that case.
        """
        from backend.shared.helpers.date_time_utils import timestamp_indian

        today_str = timestamp_indian().date().isoformat()
        from_str = (from_date or "").strip() or today_str
        to_str   = (to_date   or "").strip() or today_str

        try:
            d_from = dt_date.fromisoformat(from_str)
            d_to   = dt_date.fromisoformat(to_str)
        except ValueError as exc:
            raise HTTPException(status_code=422, detail=f"Invalid date format: {exc}")

        if d_from > d_to:
            raise HTTPException(
                status_code=422,
                detail=f"from ({from_str}) must be <= to ({to_str})",
            )

        seg_filter  = segment.strip().lower()
        kind_filter = kind.strip().lower()
        _, pnl_where = _pnl_build_where(seg_filter, kind_filter)

        params: dict[str, Any] = {"d_from": d_from, "d_to": d_to}
        if seg_filter  != "all": params["segment"] = seg_filter
        if kind_filter != "all": params["kind"]    = kind_filter

        async with async_session() as session:
            by_segment, by_account, by_symbol = await _pnl_fetch_aggregates(
                session, pnl_where, params,
            )
            daily_series, start_capital = await _pnl_fetch_daily_series(
                session, pnl_where, seg_filter, kind_filter, params,
            )
            summary = await _pnl_fetch_summary(session, pnl_where, params)

        return PnlRangeResponse(
            from_date=from_str,
            to_date=to_str,
            segment=seg_filter,
            kind=kind_filter,
            by_segment=by_segment,
            by_account=by_account,
            by_symbol=by_symbol,
            daily_series=daily_series,
            summary=summary,
            start_capital=start_capital,
        )

    # ------------------------------------------------------------------
    # P&L benchmark series
    # ------------------------------------------------------------------

    @get("/pnl/benchmarks")
    async def pnl_benchmarks(
        self,
        from_date: str | None = None,
        to_date:   str | None = None,
        symbols:   str = "NIFTY 50",
    ) -> PnlBenchmarkResponse:
        """
        Daily closing prices for Indian benchmark indices, normalised to
        % change from the first available close in the requested range.

        Query params:
          from=YYYY-MM-DD   (default: 30 days ago)
          to=YYYY-MM-DD     (default: today IST)
          symbols=NIFTY 50,SENSEX,...  (comma-separated; default: NIFTY 50)

        Each series: { symbol, name, closes: [{date, close, pct_change_from_start}] }
        """
        import asyncio

        from_str, to_str, d_from, d_to, requested = _admin_benchmark_parse_window(
            from_date, to_date, symbols,
        )

        # Run each symbol fetch in a thread so sync Kite HTTP doesn't block the loop
        loop = asyncio.get_event_loop()
        tasks = [
            loop.run_in_executor(
                None, _admin_fetch_benchmark_series, s, from_str, to_str, d_from, d_to,
            )
            for s in requested
        ]
        results = await asyncio.gather(*tasks, return_exceptions=True)

        series: list[PnlBenchmarkSeries] = []
        for i, res in enumerate(results):
            if isinstance(res, Exception):
                logger.warning(f"pnl_benchmarks: gather error for {requested[i]}: {res}")
                series.append(PnlBenchmarkSeries(symbol=requested[i], name=requested[i], closes=[]))
            else:
                series.append(res)  # type: ignore[arg-type]

        return PnlBenchmarkResponse(from_date=from_str, to_date=to_str, series=series)

    # ------------------------------------------------------------------
    # P&L CSV upload  (Kite Console P&L Statement)
    # ------------------------------------------------------------------

    @post("/pnl/upload-csv", status_code=200)
    async def pnl_upload_csv(
        self,
        data: Body(media_type=RequestEncodingType.MULTI_PART),  # type: ignore[valid-type]
    ) -> PnlCsvUploadResponse:
        """
        Upload a Kite Console P&L Statement CSV to backfill daily_book.

        Form fields:
          account  — broker account code this CSV belongs to
          date     — as-of date (YYYY-MM-DD or 'today')  [default: today IST]
          file     — the CSV file
        """
        import csv as csv_mod
        from datetime import datetime, timezone

        account_val, date_val, file_upload = _extract_upload_fields(data)

        if not account_val:
            raise HTTPException(status_code=422, detail="account field is required")
        if file_upload is None:
            raise HTTPException(status_code=422, detail="file field is required")

        target = _resolve_upload_date(date_val)

        raw_bytes = await file_upload.read()
        if not raw_bytes:
            raise HTTPException(status_code=422, detail="Uploaded file is empty")

        text_content = _decode_csv_bytes(raw_bytes)
        reader = csv_mod.DictReader(io.StringIO(text_content))
        _validate_csv_headers(reader)

        rows_to_upsert: list[dict] = []
        skipped = 0
        now_utc = datetime.now(timezone.utc)

        for raw_row in reader:
            row = _build_pnl_upsert_row(raw_row, target, account_val, now_utc)
            if row is None:
                skipped += 1
                continue
            rows_to_upsert.append(row)

        if not rows_to_upsert:
            return PnlCsvUploadResponse(inserted=0, updated=0, skipped=skipped, sample=[])

        inserted, updated = await _execute_pnl_upsert(rows_to_upsert, target, account_val)

        sample = _admin_pnl_sample_rows(rows_to_upsert)

        logger.info(
            f"Admin: pnl csv upload account={account_val} date={target} "
            f"inserted={inserted} updated={updated} skipped={skipped}"
        )
        return PnlCsvUploadResponse(
            inserted=inserted,
            updated=updated,
            skipped=skipped,
            sample=sample,
        )

    @post("/pnl/snapshot", status_code=200)
    async def trigger_pnl_snapshot(self, data: SnapshotRequest) -> SnapshotResponse:
        """
        Manually trigger a daily book snapshot for the given date.

        Body: {"date": "YYYY-MM-DD"} or {"date": "today"}.

        Only today's IST trading day is accepted (GAP-08).
        """
        from backend.api.routes.admin_snapshot_guard import check_snapshot_target
        from datetime import date as dt_date
        from backend.api.algo.daily_snapshot import snapshot_daily_book
        from backend.shared.helpers.date_time_utils import timestamp_indian

        date_str = (data.date or "").strip()
        if not date_str or date_str.lower() == "today":
            target = timestamp_indian().date()
        else:
            try:
                target = dt_date.fromisoformat(date_str)
            except ValueError:
                raise HTTPException(status_code=422, detail=f"Invalid date: {date_str!r} — use YYYY-MM-DD")
        check_snapshot_target(target, timestamp_indian().date())
        if data.market_open is not None:
            _market_open = data.market_open
        else:
            from backend.shared.helpers.date_time_utils import (
                is_any_segment_open, timestamp_indian as _ts_indian,
            )
            _market_open = await asyncio.to_thread(
                lambda: is_any_segment_open(_ts_indian())
            )

        try:
            result = await snapshot_daily_book(target_date=target, market_open=_market_open)
        except Exception as e:
            logger.error(f"Admin: pnl snapshot failed: {e}")
            raise internal_http_error(e, context="admin")

        logger.info(
            f"Admin: pnl snapshot triggered for {target} — "
            f"h={result['holdings_rows']} p={result['positions_rows']} t={result['trades_rows']}"
        )
        return SnapshotResponse(
            accounts=result["accounts"],
            holdings_rows=result["holdings_rows"],
            positions_rows=result["positions_rows"],
            trades_rows=result["trades_rows"],
            errors=result["errors"],
        )

    # ------------------------------------------------------------------
    # Outbound partner email blast
    # ------------------------------------------------------------------

    @get("/email-events")
    async def list_email_events(self, n: int = 25) -> list[dict]:
        """Recent admin/designated outbound-email events (audit log).
        Latest first. Used by the admin UI's email-history panel."""
        limit = min(max(1, n), 200)
        async with async_session() as session:
            result = await session.execute(
                select(AdminEmailEvent)
                .order_by(AdminEmailEvent.created_at.desc())
                .limit(limit)
            )
            rows = result.scalars().all()
        return [
            {
                "id":               r.id,
                "created_at":       r.created_at.isoformat(),
                "actor_username":   r.actor_username,
                "actor_role":       r.actor_role,
                "recipients":       r.recipients,
                "subject":          r.subject,
                "body_preview":     r.body_preview,
                "sent_count":       r.sent_count,
                "failed_count":     r.failed_count,
                "failures_summary": r.failures_summary,
            }
            for r in rows
        ]

    @post("/email-partners")
    async def email_partners(self, data: EmailPartnersRequest, request: Request) -> dict:
        """Send a plain-text email to selected partners.

        Both admin + designated can fire (admin_guard admits both). Returns
        { sent_count, failed_count, total, event_id, failures: [{recipient, error}] }.
        """
        subject, body = await _email_partners_validate(data)

        async with async_session() as session:
            candidates = await _email_partners_resolve_recipients(data, session)

        if len(candidates) > 100:
            raise HTTPException(
                status_code=422,
                detail=f"Recipient count {len(candidates)} exceeds the 100-recipient cap per call",
            )

        payload = getattr(request.state, "token_payload", {}) or {}
        actor_username = payload.get("sub", "unknown")
        actor_role = payload.get("role", "unknown")

        sent_count, failures, recipient_usernames = await _email_partners_send(
            list(candidates), subject, body,
        )
        failed_count = len(failures)

        failures_summary = "; ".join(
            f"{f['recipient']}: {f['error']}" for f in failures
        )[:200] if failures else ""

        async with async_session() as session:
            event = AdminEmailEvent(
                actor_username=actor_username,
                actor_role=actor_role,
                recipients=recipient_usernames,
                subject=subject,
                body_preview=body[:500],
                sent_count=sent_count,
                failed_count=failed_count,
                failures_summary=failures_summary,
            )
            session.add(event)
            await session.commit()
            event_id = event.id

        logger.info(
            f"Email-partners: actor={actor_username} "
            f"sent={sent_count}/{len(candidates)} subject={subject!r}"
        )

        return {
            "sent_count":   sent_count,
            "failed_count": failed_count,
            "total":        len(candidates),
            "event_id":     event_id,
            "failures":     failures,
        }

    @delete("/users/{username:str}", status_code=200)
    async def delete_user(self, username: str, request: Request) -> dict:
        async with async_session() as session:
            result = await session.execute(
                select(User).where(User.username == username)
            )
            user = result.scalar_one_or_none()
            if not user:
                raise HTTPException(status_code=404, detail=f"User {username!r} not found")
            self._check_action(request, user, designated_only=True, block_self=True)
            user.is_active = False
            await session.commit()
        await refresh_alert_recipients()
        return {"detail": f"User {username!r} deactivated"}

    @get("/global-switches", guards=[cap_guard("view_settings_readonly")])
    async def get_global_switches(self) -> GlobalSwitchesResponse:
        return _gs_snapshot()

    @patch("/global-switches", guards=[cap_guard("manage_settings")])
    async def update_global_switches(
        self, data: GlobalSwitchesRequest, request: Request,
    ) -> GlobalSwitchesResponse:
        """
        Flip one or both system-wide execution switches.

        Every APPLIED change (old value actually differs from new) is
        written to `audit_log` in the SAME DB transaction as the Setting
        row update — actor, timestamp, old value, new value. If the
        audit insert fails for any reason, the whole transaction rolls
        back and the switch does NOT take effect; a flip here must never
        land untracked. No-op requests (value unchanged, or both fields
        omitted) write nothing and audit nothing.

        `paper_trading_mode=True` also clears `execution.shadow_mode`
        when it was set — same invariant /api/admin/execution/mode's
        "paper" target already enforces (paper and shadow are mutually
        exclusive master states). This route intentionally does NOT
        reproduce the rest of that endpoint's side effects (branch
        gating, stopping sim/replay drivers, KiteTicker rehydrate) —
        it's a narrower, synchronous kill-switch for out-of-band
        operator/automation use, not a replacement for the navbar mode
        picker.

        Sprint 6 (D1, OD-4) — `paper_trading_mode` is refused with 400
        on prod and `halt_live_trading` is refused with 400 on dev,
        BEFORE any write — each is the wrong-branch switch's own
        namesake field, mirroring `/api/admin/execution/mode`'s
        `target not in allowed` 403 for the same wrong-branch target.

        Audit-1/F4 (P2-4) — a `paper_trading_mode` change that would
        actually flip the flag is refused with 409 when the system-wide
        non-live session is currently held by someone ELSE, via the
        SAME `execution.ensure_session_release_allowed()` gate the
        navbar's `idle` target uses — unless the caller passes
        `force=true` and resolves to `admin`/`designated`. See
        `_gs_enforce_paper_trading_ownership()`'s own docstring.
        """
        import uuid as _uuid
        from sqlalchemy import select as _select
        from backend.api.models import AuditLog, Setting
        from backend.api.routes.settings import _validate
        from backend.shared.helpers.settings import (
            get_bool, get_bool_fresh, get_string, reload_cache, upsert_setting,
        )
        from backend.shared.helpers.utils import is_prod_branch

        _gs_reject_wrong_branch_fields(data, is_prod_branch())

        payload = getattr(request.state, "token_payload", None) or {}
        actor_username = str(payload.get("sub") or "system")
        actor_role = str(payload.get("role") or "system")
        actor_user_id = None
        try:
            actor_user_id = int(payload["user_id"]) if payload.get("user_id") else None
        except (TypeError, ValueError):
            actor_user_id = None

        # Audit-1/F4/P2-4 — computed BEFORE the write transaction so a
        # 409 from the ownership gate below never opens one.
        pt_changes = _gs_collect_paper_trading_mode_change(data, get_bool)
        await _gs_enforce_paper_trading_ownership(pt_changes, payload, data.force)

        changes: list[tuple[str, str, str, str]] = []  # (key, old, new, value_type)

        async with async_session() as session:
            changes.extend(pt_changes)
            changes.extend(await _gs_collect_halt_live_trading_change(data, get_bool_fresh))

            if data.default_agent_trade_mode is not None:
                row = (await session.execute(
                    _select(Setting).where(Setting.key == "execution.default_agent_trade_mode")
                )).scalar_one_or_none()
                schema = row.schema if row else {"enum": ["paper", "live"]}
                value_type = row.value_type if row else "enum"
                new_val = _validate(value_type, data.default_agent_trade_mode, schema)
                old_val = row.value if row else get_string("execution.default_agent_trade_mode", "paper")
                if new_val != old_val:
                    changes.append(("execution.default_agent_trade_mode", old_val, new_val, value_type))

            changes.extend(_gs_collect_hold_changes(data))

            for key, old_val, new_val, value_type in changes:
                await upsert_setting(
                    key, new_val, value_type, category=key.split(".", 1)[0],
                    description="Set via PATCH /api/admin/global-switches.",
                    session=session,
                )
                session.add(AuditLog(
                    actor_user_id=actor_user_id,
                    actor_username=actor_username,
                    actor_role=actor_role,
                    action="GLOBAL_SWITCH_CHANGED",
                    category="config.global_switch",
                    method="PATCH",
                    path="/api/admin/global-switches",
                    target_type="setting",
                    target_id=key,
                    status_code=200,
                    summary=f"{key}: {old_val!r} -> {new_val!r}",
                    request_id=str(_uuid.uuid4()),
                ))

            await session.commit()

        if changes:
            await reload_cache()
            logger.info(
                f"[global-switches] {actor_username}: " +
                "; ".join(f"{k} {o!r}->{n!r}" for k, o, n, _ in changes)
            )

        return _gs_snapshot()
