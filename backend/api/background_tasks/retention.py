"""retention: split out of backend/api/background.py (zero behaviour change).

See backend/api/background.py for the facade that re-exports every name."""

from datetime import timedelta
from backend.api.background_tasks._common import logger


async def _apply_retention(
    session,
    table: str,
    ts_col: str,
    days: int,
    extra_where: str = "",
) -> int:
    """Single-statement DELETE with a time-based cutoff.

    Canonical helper used by every daily retention task so the
    pattern stays consistent and adding a new table is one line.

    Args:
        session:     Active async SQLAlchemy session (already open).
        table:       Bare table name (e.g. ``"audit_log"``).
        ts_col:      Timestamp column name (e.g. ``"created_at"``).
        days:        Rows older than this many days are deleted.
        extra_where: Optional additional SQL predicate (AND-joined),
                     e.g. ``"AND sim_mode = true"``.  Caller is
                     responsible for safe values (no user input here).

    Returns:
        Number of rows deleted (≥ 0).
    """
    from sqlalchemy import text as _text
    where = f"{ts_col} < now() - interval '{days} days'"
    if extra_where:
        where = f"{where} {extra_where}"
    res = await session.execute(_text(f"DELETE FROM {table} WHERE {where}"))
    return res.rowcount if res.rowcount >= 0 else 0


async def _purge_persistence_caches_once() -> None:
    """Purge stale rows from persistence-layer and
    operational tables.

    Persistence-layer tables
    ────────────────────────
    ohlcv_daily:          rows older than 5 years (immutable; 5y covers all UI ranges).
    instruments_snapshot: rows older than 7 days (latest snapshot sufficient;
                          anything older can be re-fetched if needed — keeps table tiny).
    holidays_snapshot:    no purge (years are tiny + useful for backtest of any year).
    intraday_bars:        rows older than 90 days (intraday rarely queried beyond 3 months).
    movers_snapshots:     rows older than 7 days (off-hours fallback; one row per day).

    Operational tables added in retention-audit sweep (Jun 2026)
    ────────────────────────────────────────────────────────────
    algo_events:          write-only diagnostic journal; rows older than
                          ``retention.algo_events_days`` (default 30) dropped.
                          184K rows at audit time → first run reclaims ~25 MB.
    algo_order_events:    per-order timeline; rows older than
                          ``retention.algo_order_events_days`` (default 90)
                          dropped.  Covers every UI query window.
    auth_tokens:          one-time verify/reset tokens; expired rows older than
                          ``retention.auth_tokens_days`` (default 7) beyond
                          their expiry are dropped.  Active tokens are untouched
                          regardless of created_at.
    """
    from sqlalchemy import text
    from backend.api.database import async_session
    from backend.shared.helpers.settings import get_int

    async def _run_once():
        # Fixed-horizon persistence tables (not configurable — these are
        # cache layers with well-understood TTLs that never need operator
        # adjustment).
        ohlcv_days    = 5 * 365   # 5 years
        instr_days    = 7
        intraday_days = 90
        movers_days   = 7         # keep last week of winners/losers snapshots

        # Configurable operational tables.
        algo_events_days       = get_int("retention.algo_events_days",       30)
        algo_oe_days           = get_int("retention.algo_order_events_days",  90)
        auth_tokens_days       = get_int("retention.auth_tokens_days",         7)

        try:
            async with async_session() as session:
                # ── Persistence-layer ──────────────────────────────────
                ohlcv_del    = await _apply_retention(
                    session, "ohlcv_daily",          "date",       ohlcv_days)
                instr_del    = await _apply_retention(
                    session, "instruments_snapshot", "date",       instr_days)
                intraday_del = await _apply_retention(session, "intraday_bars", "date", intraday_days)
                movers_del   = await _apply_retention(session, "movers_snapshots", "date", movers_days)
                from backend.api.persistence import price_snapshot_store
                await price_snapshot_store.purge(session)

                # ── Operational tables ────────────────────────────────
                ae_del = 0
                if algo_events_days > 0:
                    ae_del = await _apply_retention(
                        session, "algo_events", "timestamp", algo_events_days)

                aoe_del = 0
                if algo_oe_days > 0:
                    aoe_del = await _apply_retention(
                        session, "algo_order_events", "ts", algo_oe_days)

                # auth_tokens: drop only expired rows whose expiry is
                # older than `auth_tokens_days` so an operator who is
                # mid-reset doesn't lose their token early.
                at_del = 0
                if auth_tokens_days > 0:
                    res = await session.execute(text(
                        f"DELETE FROM auth_tokens "
                        f"WHERE expires_at < now() - interval '{auth_tokens_days} days'"
                    ))
                    at_del = res.rowcount if res.rowcount >= 0 else 0

                await session.commit()

            logger.info(
                f"Background: persistence cache purge complete — "
                f"ohlcv_daily: {ohlcv_del} row(s), "
                f"instruments_snapshot: {instr_del} row(s), "
                f"intraday_bars: {intraday_del} row(s), "
                f"movers_snapshots: {movers_del} row(s), "
                f"algo_events: {ae_del} row(s), "
                f"algo_order_events: {aoe_del} row(s), "
                f"auth_tokens: {at_del} row(s)"
            )
        except Exception as exc:
            logger.warning(f"Background: persistence cache purge failed: {exc}")
            raise

    await _run_once()


async def _purge_audit_log_once() -> None:
    """Purge old audit_log rows.

    audit_log is NOT a compliance log in the SEBI Cat-III sense (that
    role belongs to nav_daily + daily_book which are kept forever).
    It IS a forensic trail for operator investigation windows — 365
    days covers a full calendar year of action history which is more
    than enough for any incident postmortem. Operator can extend via
    /admin/settings → retention.audit_log_days.

    Setting ``retention.audit_log_days = 0`` disables the purge so
    the table can grow indefinitely during extended debugging periods.
    """
    from backend.api.database import async_session
    from backend.shared.helpers.settings import get_int

    async def _purge_once():
        days = get_int("retention.audit_log_days", 365)
        if days <= 0:
            logger.info("Background: audit_log retention disabled (days=0)")
            return
        try:
            async with async_session() as session:
                deleted = await _apply_retention(session, "audit_log", "created_at", days)
                await session.commit()
            logger.info(
                f"Background: audit_log purged {deleted} row(s) older than {days} days"
            )
        except Exception as exc:
            logger.error(f"Background: audit_log purge failed: {exc}")
            raise

    await _purge_once()


async def _purge_visitor_log_once() -> None:
    """Purge old visitor_log rows.

    visitor_log holds one row per unique (ip, UTC-date).  Row-level
    detail beyond 90 days is rarely needed — page-level aggregates are
    more useful at that horizon and take a fraction of the space.

    Setting ``retention.visitor_log_days = 0`` disables the purge so
    the table can grow indefinitely (useful during traffic investigations
    that span more than the default window).
    """
    from backend.api.database import async_session
    from backend.shared.helpers.settings import get_int

    async def _purge_once():
        days = get_int("retention.visitor_log_days", 90)
        if days <= 0:
            logger.info("Background: visitor_log retention disabled (days=0)")
            return
        try:
            async with async_session() as session:
                deleted = await _apply_retention(session, "visitor_log", "created_at", days)
                await session.commit()
            logger.info(
                f"Background: visitor_log purged {deleted} row(s) older than {days} days"
            )
        except Exception as exc:
            logger.error(f"Background: visitor_log purge failed: {exc}")
            raise

    await _purge_once()


async def _purge_impersonation_events_once() -> None:
    """Purge old impersonation_events rows.

    impersonation_events is a forensic surface — one row per sudo
    session (admin/designated views platform as partner).  365 days
    matches the audit_log horizon so the two trails are co-extensive.

    Setting ``retention.impersonation_events_days = 0`` disables the
    purge (useful during extended compliance investigations).
    """
    from backend.api.database import async_session
    from backend.shared.helpers.settings import get_int

    async def _purge_once():
        days = get_int("retention.impersonation_events_days", 365)
        if days <= 0:
            logger.info("Background: impersonation_events retention disabled (days=0)")
            return
        try:
            async with async_session() as session:
                deleted = await _apply_retention(
                    session, "impersonation_events", "started_at", days
                )
                await session.commit()
            logger.info(
                f"Background: impersonation_events purged {deleted} row(s) older than {days} days"
            )
        except Exception as exc:
            logger.error(f"Background: impersonation_events purge failed: {exc}")
            raise

    await _purge_once()


async def _purge_admin_email_events_once() -> None:
    """Purge old admin_email_events rows.

    admin_email_events records every /api/admin/email-partners POST —
    who sent what to whom.  Delivery-status audit beyond 90 days is
    rarely investigated; 90 days covers two full monthly-statement
    cycles and the most likely incident-response window.

    Setting ``retention.admin_email_events_days = 0`` disables the
    purge so the table can grow indefinitely.
    """
    from backend.api.database import async_session
    from backend.shared.helpers.settings import get_int

    async def _purge_once():
        days = get_int("retention.admin_email_events_days", 90)
        if days <= 0:
            logger.info("Background: admin_email_events retention disabled (days=0)")
            return
        try:
            async with async_session() as session:
                deleted = await _apply_retention(
                    session, "admin_email_events", "created_at", days
                )
                await session.commit()
            logger.info(
                f"Background: admin_email_events purged {deleted} row(s) older than {days} days"
            )
        except Exception as exc:
            logger.error(f"Background: admin_email_events purge failed: {exc}")
            raise

    await _purge_once()


_MARKET_CYCLE_RUNS_KEEP_DAYS = 90


async def _purge_market_cycle_runs_once(cycle_code: str, cycle_date) -> None:
    """Delete run records of one cycle older than 90 days."""
    from sqlalchemy import text
    from backend.api.database import async_session

    async with async_session() as session:
        res = await session.execute(
            text("DELETE FROM market_cycle_runs WHERE cycle_code = :c AND cycle_date < :d"),
            {"c": cycle_code,
             "d": cycle_date - timedelta(days=_MARKET_CYCLE_RUNS_KEEP_DAYS)})
        await session.commit()
    logger.info(f"Background: market_cycle_runs purged {max(res.rowcount or 0, 0)} row(s)")


_SPARKLINE_KEEP_DAYS = 30


async def _purge_sparkline_rows_once(as_of) -> None:
    """Delete daily_book sparkline rows with a session date older than 30 days, keeping
    each symbol's latest one (#136). No other daily_book kind is touched."""
    from sqlalchemy import text
    from backend.api.database import async_session

    async with async_session() as session:
        res = await session.execute(text(
            "DELETE FROM daily_book WHERE kind = 'sparkline' AND date < :d AND EXISTS "
            "(SELECT 1 FROM daily_book AS newer WHERE newer.kind = 'sparkline' "
            "AND newer.account = daily_book.account AND newer.symbol = daily_book.symbol "
            "AND newer.date > daily_book.date)"),
            {"d": as_of - timedelta(days=_SPARKLINE_KEEP_DAYS)})
        await session.commit()
    logger.info(f"Background: daily_book sparkline purge — {max(res.rowcount or 0, 0)} row(s)")
