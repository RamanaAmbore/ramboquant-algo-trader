"""post_market: split out of backend/api/background.py (zero behaviour change).

See backend/api/background.py for the facade that re-exports every name."""

import asyncio
from datetime import date, datetime, timedelta, time as dtime
from typing import Optional
import pandas as pd
from backend.shared.helpers.date_time_utils import timestamp_indian, timestamp_display
from backend.shared.helpers.utils import config
from backend.api.background_tasks.market_status import _default_seg_state, _get_segments
from backend.api.background_tasks.broker_fetch import (
    _fetch_holdings_direct,
    _fetch_margins_direct,
    _fetch_positions_direct,
    _rebuild_positions_summary,
)
from backend.api.background_tasks._common import _run, logger
from backend.api.helpers.post_market_markers import CLOSE_KEY, NAV_KEY, close_window, mark_done, marker_is
from backend.shared.helpers import market_times as _mt


# Tracks the last date _task_expiry_check successfully ran its engine pass.
# Prevents restart-after-09:20 from skipping today entirely by detecting
# that we have not yet run on today's date.
_expiry_last_run_date: "date | None" = None


# ---------------------------------------------------------------------------
# Litestar lifecycle hooks
# ---------------------------------------------------------------------------

def _bg_parse_expiry_check_time(cfg_time: str) -> tuple[int, int]:
    """Parse 'HH:MM' string → (hh, mm). Falls back to (9, 20) on bad input."""
    try:
        hh_s, mm_s = cfg_time.split(":", 1)
        hh, mm = int(hh_s), int(mm_s)
        if not (0 <= hh < 24 and 0 <= mm < 60):
            raise ValueError("out of range")
        return hh, mm
    except Exception:
        logger.warning(f"Background: algo.expiry_check_time={cfg_time!r} invalid, defaulting to 09:20")
        return 9, 20


async def _task_expiry_check() -> None:
    """Check once daily at 09:20 IST whether today is an expiry day.

    2026-11-23 fix (Part C): this task NO LONGER calls `engine.run()` —
    the one actual close action, confirmed by grep, flagged by the
    commit that retires this call, and by CLAUDE.md's own "Expiry
    pre-close alert + auto-close" entry. It used to construct its own
    `ExpiryEngine` with no `agent_id` (`ExpiryEngine(on_event=...)`,
    no `agent_id=` kwarg), so any HELD row it staged could never be
    auto-released by `_task_agent_close_auto_release` (which requires
    a real `agent_id` to check the kill switch) — an unreleasable hold
    that sat forever until an operator noticed and clicked Release by
    hand. The real close path is now owned exclusively by the agent
    engine's `expiry-day-itm-auto-close` (`_action_live_expiry_auto_
    close`, `actions_live.py`), which always passes a real `agent_id`
    and wires a concrete auto-release deadline. `close_positions()`
    itself also now refuses outright to stage a HELD row with no
    `agent_id` (defense in depth — see its own docstring), so even a
    FUTURE caller that reintroduces this exact mistake is refused
    rather than silently reproducing the bug.

    2026-11-24 fix (audit finding #16): the morning detection scan
    itself is now removed too. It made a real daily broker round-trip
    (positions + instruments) solely to log/broadcast
    `expiry_day_detected` — confirmed via grep (and pinned by
    `test_expiry_day_detected_has_zero_consumers`) to have zero
    consumers in frontend or backend. Against this project's own
    closed-window/unnecessary-broker-call discipline, that cost was
    never justified by the information it produced: "do I hold
    anything expiring today" is already reported, far more usefully
    (with moneyness/position breakdown), by `expiry-day-preclose-
    alert` and the two morning-preview agents, which run on real
    agent-engine cycles rather than a second, independent broker call.
    This task is kept (not deleted outright) purely as the scheduling
    skeleton + prod-only safety gate, in case a future cheap, non-
    broker-touching daily check wants this time slot.

    SAFETY GATE — prod only. expiry.py → chase.py::_place_order calls
    broker.place_order() (via chase_order(), which itself aborts on a
    non-prod branch — chase.py:3713). This task-level gate additionally
    stops a non-prod run from running the expiry close path at all.
    Without it dev would race prod to close the same
    Kite-account positions tomorrow (both environments share
    secrets.yaml::kite_accounts). The bg-expiry task itself runs on
    both, but exits immediately on non-main branches.
    """
    from backend.shared.helpers.utils import is_prod_branch
    if not is_prod_branch():
        logger.info("Background: bg-expiry inert on non-main branch "
                    "(expiry close orders are prod-only — see CLAUDE.md)")
        while not is_prod_branch():
            await asyncio.sleep(300)
        return

    from backend.shared.helpers.settings import get_string
    global _expiry_last_run_date
    while True:
        now = timestamp_indian()
        today = now.date()
        # Schedule for algo.expiry_check_time IST daily (default 09:20).
        # Operator can update via /admin/settings (e.g. "15:00" for an
        # EOD-only close window) — re-read each loop so changes apply
        # on the next cycle without a service restart.
        cfg_time = get_string("algo.expiry_check_time", "09:20") or "09:20"
        hh, mm = _bg_parse_expiry_check_time(cfg_time)
        check_time = now.replace(hour=hh, minute=mm, second=0, microsecond=0)
        if now >= check_time:
            if _expiry_last_run_date != today:
                delay_s = 0.0  # past scheduled time but haven't run today — fire immediately
            else:
                check_time += timedelta(days=1)
                delay_s = max(0.0, (check_time - now).total_seconds())
        else:
            delay_s = max(0.0, (check_time - now).total_seconds())
        if delay_s:
            logger.info(f"Background: expiry check sleeping {delay_s/3600:.1f}h until {check_time.strftime('%H:%M')} IST")
            await asyncio.sleep(delay_s)

        try:
            # 2026-11-24 fix (audit finding #16): no broker call here
            # any more — see this function's own docstring. Real
            # detection/alerting is owned by the expiry-day-{mcx,nse}-
            # preclose-alert pair (exchange-pure split 2026-11-26) and
            # the morning-preview agents, which already run on the
            # agent engine's own cycle.
            logger.info("Background: daily expiry-check tick — no broker call; "
                        "see expiry-day-mcx-preclose-alert / expiry-day-nse-preclose-alert "
                        "for real-time status")
            today = timestamp_indian().date()
            _expiry_last_run_date = today
        except Exception as e:
            logger.error(f"Background: expiry check failed: {e}")


async def _task_nav_compute() -> None:
    """
    Firm-level NAV snapshot daily at 16:00 IST (15 min after the
    per-strategy snapshot task; 30 min after NSE equity close so the
    day's MTM is settled). Writes one row per day into `nav_daily`
    via the idempotent upsert in `nav.write_nav_snapshot()`.

    On boot, if today's NAV row is missing AND it's already past
    16:00 IST AND markets are closed, fire one immediately so the
    /nav page doesn't show a stale curve. Otherwise sleep to the
    next 16:00 IST and tick from there.

    Per-day failures log + drop; the next day's run picks up the
    cadence on its own.
    """
    from backend.api.algo.nav import write_nav_snapshot
    from backend.shared.helpers.date_time_utils import timestamp_indian
    import asyncio as _asyncio

    while True:
        now_ist = timestamp_indian()
        target = now_ist.replace(hour=16, minute=0, second=0, microsecond=0)
        if now_ist >= target:
            target = target + timedelta(days=1)
        sleep_s = max(0, (target - now_ist).total_seconds())
        logger.info(
            f"_task_nav_compute: sleeping {sleep_s/3600:.2f}h "
            f"until {target.isoformat()}"
        )
        await _asyncio.sleep(sleep_s)
        try:
            snap = await write_nav_snapshot()
            logger.info(
                f"_task_nav_compute: wrote NAV ₹{snap['nav']:,.0f} for "
                f"{timestamp_indian().date().isoformat()}"
            )
            try:
                from backend.api.audit import write_audit_event
                write_audit_event(
                    category="system.nav",
                    action="NAV_SNAPSHOT",
                    actor_username="system",
                    actor_role="system",
                    target_type="nav_daily",
                    target_id=timestamp_indian().date().isoformat(),
                    summary=(f"₹{snap['nav']:,.0f} · cash=₹{snap.get('cash_total',0):,.0f}"
                             f" · pos=₹{snap.get('positions_mtm',0):,.0f}"
                             f" · hold=₹{snap.get('holdings_mtm',0):,.0f}")[:1000],
                )
            except Exception:
                pass
        except Exception as exc:
            logger.warning(f"_task_nav_compute: cycle failed: {exc}")
            try:
                from backend.api.audit import write_audit_event
                write_audit_event(
                    category="system.nav",
                    action="NAV_SNAPSHOT_FAILED",
                    actor_username="system",
                    actor_role="system",
                    target_type="nav_daily",
                    target_id=timestamp_indian().date().isoformat(),
                    summary=f"compute failed: {exc}"[:1000],
                    status_code=500,
                )
            except Exception:
                pass


async def _task_monthly_statement() -> None:
    """
    Auto-email LP monthly statements. Wakes daily at 02:00 IST and
    processes any (LP, prior-month) pair that doesn't yet have a
    `monthly_statements` row.

    Cadence rationale:
    - 02:00 IST is well outside the broker-quota window and gives
      `_task_nav_compute` (16:00 IST the prior day) ten hours to
      settle the period's closing NAV.
    - "Prior month" is derived from today's IST date, so the first
      wake on or after the 1st of any month fires. If the server is
      down on the 1st, the 2nd's wake catches up — same row, same
      unique-key, same idempotency guarantee.
    - The DB unique constraint on (user, year, month) is the actual
      lock; if two wakes race (operator manually triggers + cron
      fires), the second INSERT 23505s and we skip cleanly.

    Failures (PDF render, SMTP) land in `monthly_statements.error`
    so admin can inspect; manually deleting the row queues a retry
    on the next wake.

    Gated by `is_enabled('mail')` so dev branches don't blast LPs
    with statements.
    """
    import asyncio as _asyncio
    from datetime import date as _date
    from sqlalchemy import select as _select
    from backend.api.database import async_session
    from backend.api.models import MonthlyStatement, User
    from backend.shared.helpers.date_time_utils import timestamp_indian
    from backend.shared.helpers.utils import is_enabled

    while True:
        now_ist = timestamp_indian()
        target = now_ist.replace(hour=2, minute=0, second=0, microsecond=0)
        if now_ist >= target:
            target = target + timedelta(days=1)
        sleep_s = max(0, (target - now_ist).total_seconds())
        logger.info(
            f"_task_monthly_statement: sleeping {sleep_s/3600:.2f}h "
            f"until {target.isoformat()}"
        )
        await _asyncio.sleep(sleep_s)

        # Two gates: branch-level mail capability (dev/prod) +
        # operator-opt-in setting. The setting defaults to False so
        # deploying this code doesn't auto-fire to every LP at the
        # next 02:00 IST — operator must flip it on from /admin/
        # settings after validating PDFs via the admin Preview
        # button.
        if not is_enabled("mail"):
            logger.info("_task_monthly_statement: mail capability off, skipping")
            continue
        from backend.shared.helpers.settings import get_bool as _get_bool
        if not _get_bool("notifications.monthly_statement_email", False):
            logger.info("_task_monthly_statement: setting opt-in off, skipping")
            continue

        # Prior-month period = (year, month) before today's IST.
        today = timestamp_indian().date()
        first_of_this_month = _date(today.year, today.month, 1)
        prior_period_end = first_of_this_month - timedelta(days=1)
        period_year  = prior_period_end.year
        period_month = prior_period_end.month

        try:
            async with async_session() as s:
                eligible = (await s.execute(
                    _select(User).where(
                        User.is_active.is_(True),
                        User.share_pct > 0,
                        User.email.is_not(None),
                        User.email != "",
                    )
                )).scalars().all()
                # IDs of users already sent this period — single query
                # to avoid one round-trip per LP. With <10 LPs this is
                # negligible either way, but keeps the pattern clean.
                already_sent = (await s.execute(
                    _select(MonthlyStatement.user_id).where(
                        MonthlyStatement.period_year  == period_year,
                        MonthlyStatement.period_month == period_month,
                    )
                )).scalars().all()
            sent_ids = set(already_sent)
            pending = [u for u in eligible if u.id not in sent_ids]
            if not pending:
                logger.info(
                    f"_task_monthly_statement: nothing to send for "
                    f"{period_year}-{period_month:02d} (eligible={len(eligible)})"
                )
                continue

            logger.info(
                f"_task_monthly_statement: processing {len(pending)} LPs "
                f"for period {period_year}-{period_month:02d}"
            )
            sent_ok = 0
            for user in pending:
                await _send_one_monthly_statement(user, period_year, period_month)
                sent_ok += 1
                # Gentle pacing so a burst of SMTP doesn't get
                # rate-limited by Hostinger. Even 10 LPs only costs
                # 10s total.
                await _asyncio.sleep(1)

            logger.info(
                f"_task_monthly_statement: done "
                f"({sent_ok}/{len(pending)} sent)"
            )

        except Exception as exc:
            logger.warning(f"_task_monthly_statement: cycle failed: {exc}")


async def _bg_compute_and_send_statement(
    user,
    period_year: int,
    period_month: int,
    compute_statement,
    render_statement_pdf,
    send_email,
) -> tuple[Optional[str], bytes, list[str]]:
    """Compute, render, and email one LP's monthly statement.

    Returns (error_str_or_None, pdf_bytes, recipients)."""
    import asyncio as _asyncio
    error: Optional[str] = None
    pdf_bytes: bytes = b""
    recipients: list[str] = []
    try:
        data = await compute_statement(user.id, period_year, period_month)
        if data is None:
            error = "No NAV data for this period"
        else:
            pdf_bytes = await _asyncio.to_thread(render_statement_pdf, data)
            recipients = [user.email]
            subject = f"RamboQuant statement — {data.period_start.strftime('%b %Y')}"
            html_body = _monthly_statement_html(user, data)
            ok, msg = await _asyncio.to_thread(
                send_email,
                user.display_name or user.username,
                user.email,
                subject,
                html_body,
                attachments=[(
                    pdf_bytes,
                    f"ramboquant_{period_year:04d}_{period_month:02d}.pdf",
                    "application/pdf",
                )],
            )
            if not ok:
                error = f"SMTP: {msg}"
    except Exception as exc:
        error = f"render/send: {exc}"
    return error, pdf_bytes, recipients


def _bg_statement_audit(
    user,
    period_year: int,
    period_month: int,
    error: Optional[str],
    pdf_bytes: bytes,
    recipients: list[str],
) -> None:
    """Write the monthly-statement audit row (non-raising)."""
    try:
        from backend.api.audit import write_audit_event
        write_audit_event(
            category="system.statement",
            action=("STATEMENT_SENT" if not error else "STATEMENT_FAILED"),
            actor_username="system",
            actor_role="system",
            target_type="user",
            target_id=str(user.id),
            summary=(f"{period_year}-{period_month:02d} → "
                     f"{', '.join(recipients) or '?'}"
                     + (f" · ERROR: {error}" if error else
                        f" · {len(pdf_bytes)} bytes"))[:1000],
            status_code=(200 if not error else 500),
        )
    except Exception as _aud_e:
        logger.debug(f"statement audit skipped: {_aud_e}")


async def _send_one_monthly_statement(user, period_year: int, period_month: int) -> None:
    """Helper: compute → render → email → audit for one LP. Each
    failure surface inserts a `monthly_statements` row with `error`
    set so the operator can see what went wrong; deleting the row
    requeues the LP for the next bg wake."""
    import asyncio as _asyncio
    from datetime import datetime as _datetime, timezone as _tz
    from sqlalchemy.exc import IntegrityError as _IntegrityError
    from backend.api.algo.investor_statement import (
        compute_statement, render_statement_pdf,
    )
    from backend.api.database import async_session
    from backend.api.models import MonthlyStatement
    from backend.shared.helpers.mail_utils import send_email

    error, pdf_bytes, recipients = await _bg_compute_and_send_statement(
        user, period_year, period_month,
        compute_statement, render_statement_pdf, send_email,
    )

    try:
        async with async_session() as s:
            row = MonthlyStatement(
                user_id=user.id,
                period_year=period_year,
                period_month=period_month,
                sent_at=(_datetime.now(_tz.utc) if not error else None),
                recipients_json=recipients,
                pdf_size_bytes=len(pdf_bytes) or None,
                error=error,
            )
            s.add(row)
            await s.commit()
    except _IntegrityError:
        # Concurrent run inserted first — fine. We've already sent
        # the email; the prior row is the source of truth.
        logger.info(
            f"_send_one_monthly_statement: dup row for u={user.id} "
            f"{period_year}-{period_month:02d} (race / catch-up)"
        )
    except Exception as exc:
        # Row insert failed but email may have gone out. Log loudly
        # — next day's run will re-fire (no row = LP gets a second
        # copy). Operator should manually delete + re-trigger
        # corrective action.
        logger.error(
            f"_send_one_monthly_statement: audit row insert failed for "
            f"u={user.id} {period_year}-{period_month:02d}: {exc}"
        )

    if error:
        logger.warning(
            f"_send_one_monthly_statement: u={user.id} "
            f"{period_year}-{period_month:02d}: {error}"
        )
    else:
        logger.info(
            f"_send_one_monthly_statement: u={user.id} "
            f"{period_year}-{period_month:02d}: sent ({len(pdf_bytes)} bytes)"
        )
    _bg_statement_audit(user, period_year, period_month, error, pdf_bytes, recipients)


def _monthly_statement_html(user, data) -> str:
    """Cream/champagne HTML body matching the LP portal palette.
    Plain inline-styled HTML so it renders consistently across
    Gmail / Outlook / Apple Mail without CSS class support."""
    period_label = data.period_start.strftime("%b %Y")
    fmt_inr = lambda v: _html_inr(v)
    fmt_pct = lambda v: "—" if v is None else f"{'+' if v >= 0 else ''}{v * 100:.2f}%"
    pnl_colour = lambda v: "#14653a" if (v or 0) > 0 else ("#962d2d" if (v or 0) < 0 else "#2a2418")

    return f"""\
<!DOCTYPE html>
<html><body style="margin:0; padding:0; background:#fdfaf2; color:#2a2418; font-family:-apple-system,BlinkMacSystemFont,sans-serif;">
<table width="100%" cellpadding="0" cellspacing="0" style="background:#fdfaf2; padding:20px 0;">
  <tr><td align="center">
    <table width="600" cellpadding="0" cellspacing="0" style="max-width:600px; background:#ffffff; border:1px solid #e7e0cf; border-radius:8px;">
      <tr><td style="background:#d4920c; padding:14px 22px;">
        <div style="color:#ffffff; font-weight:800; font-size:16px; letter-spacing:0.06em;">RAMBOQUANT ANALYTICS LLP</div>
        <div style="color:#fffaee; font-size:11px; margin-top:2px;">Statement of Account · {period_label}</div>
      </td></tr>
      <tr><td style="padding:22px 24px;">
        <p style="margin:0 0 14px; font-size:14px;">Hello {user.display_name or user.username},</p>
        <p style="margin:0 0 18px; font-size:13px; line-height:1.55;">
          Your RamboQuant statement for <strong>{period_label}</strong> is attached. A quick summary:
        </p>
        <table width="100%" cellpadding="0" cellspacing="0" style="font-size:13px; margin-bottom:18px;">
          <tr><td style="padding:4px 0; color:#8b7340;">Closing slice</td>
              <td align="right" style="padding:4px 0; font-weight:700; color:#d4920c;">{fmt_inr(data.closing_share)}</td></tr>
          <tr><td style="padding:4px 0; color:#8b7340;">Period P&L</td>
              <td align="right" style="padding:4px 0; font-weight:700; color:{pnl_colour(data.share_period_delta)};">
                {fmt_inr(data.share_period_delta)} ({fmt_pct(data.share_period_pct)})
              </td></tr>
          <tr><td style="padding:4px 0; color:#8b7340;">Since-inception P&L</td>
              <td align="right" style="padding:4px 0; font-weight:700; color:{pnl_colour(data.cumulative_pnl)};">
                {fmt_inr(data.cumulative_pnl)} ({fmt_pct(data.cumulative_pnl_pct)})
              </td></tr>
          <tr><td style="padding:4px 0; color:#8b7340;">Your share of fund</td>
              <td align="right" style="padding:4px 0; font-weight:700;">{data.share_pct:.2f}%</td></tr>
        </table>
        <p style="margin:0 0 14px; font-size:12px; color:#8b7340; line-height:1.55;">
          The attached PDF carries the full breakdown — daily NAV, opening / closing
          slice, and the firm's NAV movement for the period.
        </p>
        <p style="margin:0; font-size:12px; color:#8b7340; line-height:1.55;">
          For questions or to update your contact details, reply to this email.
        </p>
      </td></tr>
      <tr><td style="padding:16px 24px; border-top:1px solid #e7e0cf; font-size:11px; color:#8b7340;">
        RamboQuant Analytics LLP · <a href="https://ramboq.com" style="color:#d4920c; text-decoration:none;">ramboq.com</a>
      </td></tr>
    </table>
  </td></tr>
</table>
</body></html>"""


def _html_inr(v: Optional[float]) -> str:
    if v is None:
        return "—"
    abs_v = abs(v)
    sign = "-" if v < 0 else ""
    if abs_v >= 1e7:
        return f"{sign}₹{abs_v / 1e7:,.2f} Cr"
    if abs_v >= 1e5:
        return f"{sign}₹{abs_v / 1e5:,.2f} L"
    return f"{sign}₹{int(round(abs_v)):,}"


# ---------------------------------------------------------------------------
# Post-market cron helpers
# ---------------------------------------------------------------------------

async def _run_close_once(state: dict) -> None:
    """Once-daily close-summary sweep — MCX only.

    The trading day spans two close events (NON-MCX/equity ~15:30 IST,
    MCX ~23:30 IST — see CLAUDE.md "Market daily window"), but only ONE
    market-closure report is sent: after MCX settles. Sending it earlier,
    at the NON-MCX close, would report a partial day (MCX still trading)
    hours before the book is actually final. The underlying holdings/
    positions/margins fetch below is always the FULL cross-exchange book
    (never filtered to a segment's own exchanges), so the single MCX-
    triggered report already reflects the complete day across both NSE
    and MCX — no data is lost by skipping the NON-MCX trigger entirely.

    2026-10-28 operator instruction: "even close summary should happen
    only on market open day." The old gate was a bare `now.weekday() < 5`
    — Mon-Fri only, no holiday-calendar lookup at all — so a weekday MCX
    holiday fired the close summary anyway. The gate now calls
    `_market_status_for_segment("commodity", now)`, the same
    calendar-only "is this segment scheduled to trade today" resolver the
    05:35 IST market-status report already uses (see CLAUDE.md "05:35 IST
    market-status alert" / `grammar_tokens/action_send_market_status.py`).
    That function, not a bare `is_trading_day(today, fetch_holidays("MCX"))`
    check, is required here: a plain holiday-set lookup would wrongly
    suppress this report on an MCX evening-open holiday (COM-listed date,
    morning closed, evening trades 17:00-23:30 per
    `evening_open_on_holidays: true` in the commodity YAML block) — a day
    that genuinely needs its close report. `_market_status_for_segment`
    already gets that case right (special-session override > weekend >
    holiday-with-evening-open > holiday > plain weekday), so it is reused
    rather than re-implemented.
    """
    from backend.shared.helpers.utils import is_enabled
    if not is_enabled('market_summary'):
        return
    from backend.shared.helpers.alert_utils import send_summary
    from backend.shared.helpers.summarise import (
        summarise_holdings as _summarise_holdings,
        summarise_positions as _summarise_positions,
    )
    from backend.shared.helpers.settings import get_int as _get_int
    from backend.shared.helpers.app_message import AppMessage, fire as _fire

    close_offset = _get_int(
        "performance.close_summary_offset_min",
        config.get("close_summary_offset_minutes", 15),
    )
    now   = timestamp_indian()
    today = now.date()
    segments = _get_segments()
    seg_state = state.setdefault("close_seg_state", _default_seg_state())

    for seg in segments:
        if seg["name"] != "MCX":
            # Non-MCX (equity) close is intentionally silent — see
            # docstring above. No bookkeeping needed: this segment's
            # trigger is simply never evaluated.
            continue
        ss = seg_state[seg["name"]]
        if ss["last_close"] == today or marker_is(CLOSE_KEY, today):
            continue
        close_trigger, close_deadline = close_window(now, seg["hours_end"], close_offset)

        if close_trigger <= now < close_deadline:
            from backend.api.algo.grammar_tokens.action_send_market_status import (
                _market_status_for_segment,
            )
            try:
                mcx_status = await _market_status_for_segment("commodity", now)
                mcx_traded_today = bool(mcx_status.get("open"))
            except Exception as e:
                # Fail OPEN (send) rather than silently losing the one
                # report of the day on a transient holiday-calendar
                # lookup failure — matches `_market_status_for_segment`'s
                # own internal fail-open convention on each of its
                # sub-fetches.
                logger.warning(
                    f"Background[cron]: close-summary trading-day check "
                    f"failed for {seg['name']} (sending anyway): {e}"
                )
                mcx_traded_today = True

            if not mcx_traded_today:
                # Confirmed non-trading day for MCX (weekend or a holiday
                # with no evening-open exception) — mark handled so this
                # branch doesn't re-evaluate the calendar on every
                # subsequent 30s tick for the rest of the day.
                ss["last_close"] = today
                logger.info(
                    f"Background[cron]: close summary skipped for "
                    f"{seg['name']} — not a trading day "
                    f"({mcx_status.get('reason') if isinstance(mcx_status, dict) else None})"
                )
                continue

            try:
                try:
                    (df_h, sum_h), (df_p, sum_p) = await asyncio.wait_for(
                        _run(lambda: (_fetch_holdings_direct(), _fetch_positions_direct())),
                        timeout=45,
                    )
                    # Converge onto the same baseline-diff Day P&L SSOT
                    # `_perf_fetch_all_broker_data` uses (positions.py:628-637)
                    # — `_fetch_positions_direct` itself only has the legacy
                    # `apply_day_change_backstop` summary available (it runs
                    # sync, in a thread executor, with no event loop for the
                    # async baseline-pnl DB lookup). Patch prev_close /
                    # prev_settlement_pnl here (async, on the main loop) then
                    # rebuild the summary via `_rebuild_positions_summary` so
                    # this close-summary alert path never disagrees with the
                    # live /api/positions route or the performance-refresh
                    # NavStrip rollup on the same underlying data.
                    try:
                        from backend.api.routes.positions import _override_stale_close_from_snapshot
                        await _override_stale_close_from_snapshot(df_p)
                        sum_p = _rebuild_positions_summary(df_p)
                    except Exception as _poe:
                        logger.warning(
                            f"[BROKER-DAILY] close-summary positions close-override "
                            f"failed (summary unchanged): {_poe}"
                        )
                except asyncio.TimeoutError:
                    logger.warning("[BROKER-TIMEOUT] account=all op=holdings+positions timeout=45s")
                    df_h, sum_h, df_p, sum_p = pd.DataFrame(), pd.DataFrame(), pd.DataFrame(), pd.DataFrame()

                try:
                    df_margins = await asyncio.wait_for(
                        _run(_fetch_margins_direct), timeout=45
                    )
                except asyncio.TimeoutError:
                    logger.warning("[BROKER-TIMEOUT] account=all op=margins timeout=45s")
                    df_margins = pd.DataFrame()

                ist_display = timestamp_display()
                _sh = _summarise_holdings(df_h, sum_h, None)
                _sp = _summarise_positions(df_p)
                _label = seg["name"].capitalize()
                # 2026-11-06 (operator SSOT instruction: "the source is
                # process that generated error... keeping the name as
                # agent is not correct") — a literal process name, not a
                # fake-agent lookup: this scheduled close-summary cron
                # has no known trigger. Replaces the prior
                # `get_agent_id_by_slug("market-summary")` round-trip
                # (and its own resolve-failure warning, now moot — a
                # literal string can never fail to resolve).
                await _run(lambda: send_summary(_sh, _sp, ist_display, "close",
                                                label=_label,
                                                df_margins=df_margins,
                                                df_positions=df_p,
                                                source_type="process",
                                                source_name="Market summary"))
                ss["last_close"] = today
                await mark_done(CLOSE_KEY, today)
                logger.info(f"Background[cron]: close summary sent for {seg['name']}")
                _fire(AppMessage(
                    level="info",
                    tags=["summary", seg["name"]],
                    title=f"{_label} Close",
                    body=f"{_label} close summary sent · {ist_display}",
                ))
            except Exception as e:
                logger.error(f"Background[cron]: close summary failed for {seg['name']}: {e}")


# Last-ditch grace period (2026-09-27 council audit, second-pass
# refinement) — write_nav_snapshot() is called with force=True once IST
# clock time reaches `target + _NAV_FORCE_GRACE`, guaranteeing a
# nav_daily row lands for the day even during a prolonged single-account
# outage. RELATIVE to `target` (not a fixed clock time) deliberately:
#   • MCX's close_time (hence `target` ≈ close+15min) can move via
#     `market_special_sessions` / a snapshot_time override — a FIXED
#     23:55 cutoff could land AT OR BEFORE a retuned `target`, meaning
#     the very first attempt would already be forced and the skip-and-
#     retry protection would never run for that day at all.
#   • The MCX-holiday / weekend fallback (`target` ≈ 15:45 or 16:00) has
#     a MUCH longer 23:45-midnight-equivalent window than the normal
#     23:45 case — a fixed 23:55 cutoff would mean ~8 HOURS of 30s-
#     interval retries (broker fetch + a WARNING log line each) before
#     ever forcing, which is its own operational problem.
# See _run_nav_compute_once's docstring for the full rationale.
_NAV_FORCE_GRACE = timedelta(minutes=10)


def _nav_resolve_clamped_target(mcx_rows: list, non_mcx_rows: list) -> dtime:
    """Resolve `_run_nav_compute_once`'s trigger `target`, extracted to
    keep that function's own cyclomatic complexity under the project's
    radon D-grade gate (pushed from C(15) to D(21) by the inline
    same-day-clamp branches before this extraction).

    Resolution order: MCX's own effective snapshot time, else NON-MCX's
    (MCX holiday/weekend), else the fixed `dtime(16, 0)` last resort.
    Whichever row supplies the value, if THAT row's own `close_time +
    15 min` derivation crosses midnight
    (`exchange_clock._effective_snapshot_day_offset(row) == 1` — e.g.
    MCX's winter non-agri close, 23:55 IST), the target is clamped to
    `dtime(23, 59)` the SAME day instead of the unclamped value rolling
    to the next calendar day — see `_run_nav_compute_once`'s own
    docstring for the operator-chosen tradeoffs this accepts.
    """
    from backend.api.helpers.exchange_clock import (
        _effective_snapshot_time, _effective_snapshot_day_offset,
    )

    target = _effective_snapshot_time(mcx_rows[0]) if mcx_rows else None
    if target is not None and mcx_rows and _effective_snapshot_day_offset(mcx_rows[0]) == 1:
        return _mt.DAY_END  # same-day clamp
    if target is not None:
        return target

    target = _effective_snapshot_time(non_mcx_rows[0]) if non_mcx_rows else None
    if target is not None and non_mcx_rows and _effective_snapshot_day_offset(non_mcx_rows[0]) == 1:
        return _mt.DAY_END  # defensive — NON-MCX never wraps today, kept for symmetry
    if target is not None:
        return target

    return dtime(16, 0)


async def _run_nav_compute_once(state: dict) -> None:
    """Write a NAV snapshot once per day, at the MCX EOD settlement moment
    (MCX close + 15 min ≈ 23:45 IST) — not a fixed 16:00 IST.

    2026-09 fix: the previous fixed `dtime(16, 0)` gate fired hours BEFORE
    MCX's actual close (23:30 IST — MCX trades until then per the Commodity
    segment hours), so the "daily" NAV snapshot always shipped with that
    day's commodity P&L still mid-session, never a true end-of-day figure.
    This reuses the SAME effective-snapshot-time mechanism
    `_sg_recover_mcx_snapshot` (above) already uses for the MCX EOD
    `daily_book` write — `exchange_clock._effective_gate_rows("MCX")` +
    `_effective_snapshot_time(row)` (close_time + `snapshot_time` override,
    else close_time + 15 min) — rather than a second independent literal,
    so both consumers move together if the operator ever retunes MCX's
    close time or a per-day override row.

    `_effective_gate_rows` returns holiday-override rows (open_time=None)
    too, so `_effective_snapshot_time` naturally returns None on an
    MCX-specific holiday (and on full non-trading days — weekends,
    firm-wide holidays) — in that case we fall back to NON-MCX's own
    effective snapshot time (≈15:45 IST) so a same-day NAV row still lands
    for LPs on an equity-only session, rather than silently skipping the
    day; if that too is unavailable (both gates closed), fall back to the
    old fixed 16:00 IST as a last resort.

    The once-per-day latch (`state["nav_done"] == today`) is unchanged —
    still resets naturally at IST date rollover and is popped on a
    skipped write below so the next poll (30s cadence) retries.

    `write_nav_snapshot(force=...)` (2026-09-27 council audit, second-pass
    refinement): the skip-on-understated retry window is short and finite
    — this function only fires between the scheduled snapshot time
    (`target`, ~23:45 IST on a normal day) and IST midnight (`now.time()
    < target` stops firing once `today` rolls over), and there is no
    backfill path for a missed day. Passing `force=True` once the clock
    reaches `target + _NAV_FORCE_GRACE` guarantees SOME row lands for the
    day even during a prolonged single-account outage, rather than
    losing the day permanently — see `_NAV_FORCE_GRACE`'s own docstring
    for why this is relative to `target` rather than a fixed clock time.
    See `write_nav_snapshot`'s own docstring for the full write-policy
    rationale.

    2026-11-21 fix (operator-chosen "same-day clamp") — `target` is a
    BARE time with no date, and `today = now.date()` is a bare calendar
    date, not session-aware. MCX's winter non-agri close (23:55 IST)
    derives a snapshot trigger (`close_time + 15 min`) that crosses
    midnight to 00:10 the NEXT calendar day
    (`exchange_clock._effective_snapshot_day_offset` returns 1 for this
    row). Left alone, `now.time() < target` would be false at almost
    ANY time of day once that happens — confirmed empirically — firing
    a mid-session NAV write almost immediately once `nav_done` resets
    for the new day. Operator-chosen fix shape (not a session-dated
    latch, which would also need the latch/`target_date` semantics
    rewritten): when the resolved row's own derivation wraps, CLAMP
    `target` to 23:59 the SAME day rather than letting it roll to
    tomorrow. This reuses the identical clamp-to-23:59 pattern the
    `_cutoff` fallback below already applies to the force-write grace
    deadline — accepted tradeoffs: NAV fires ~4 minutes after the real
    close instead of ~15, and the force-write grace window collapses to
    (near-)zero on such a day, exactly like the pre-existing `_cutoff`
    fallback's own documented tradeoff for an unusually late target.
    """
    from backend.api.algo.nav import write_nav_snapshot
    from backend.api.helpers.exchange_clock import _effective_gate_rows

    now   = timestamp_indian()
    today = now.date()
    if state.get("nav_done") == today or marker_is(NAV_KEY, today):
        return

    target = _nav_resolve_clamped_target(
        _effective_gate_rows("MCX"), _effective_gate_rows("NON-MCX"),
    )
    if now.time() < target:
        return
    state["nav_done"] = today
    _cutoff_dt = datetime.combine(today, target) + _NAV_FORCE_GRACE
    # If target + grace would roll past midnight (an unusually late
    # target — e.g. a retuned MCX close), fall back to 23:59 so the
    # force-write guarantee still fires SOME time today rather than
    # never (the skip-and-retry protection window is simply shorter on
    # such a day — unavoidable given "must resolve before midnight").
    _cutoff = _cutoff_dt.time() if _cutoff_dt.date() == today else _mt.DAY_END
    force_write = now.time() >= _cutoff
    try:
        # 2026-09-28 audit fix — write_nav_snapshot() computes
        # target=target_date or timestamp_indian().date() AFTER its own
        # (potentially slow) compute_firm_nav() call, which is exactly
        # the operation the force-write path exists to cover when it's
        # degraded/slow (a "prolonged single-account outage" — meaning
        # broker calls are timing out, not just erroring instantly). If
        # that call straddles IST midnight, the un-pinned default lands
        # the row on the NEXT calendar day even though `today` (this
        # function's own, already-stable anchor, captured before any of
        # this started) is the day the snapshot is actually FOR. Pass it
        # through explicitly so the write always lands on the day the
        # retry/force logic above was reasoning about.
        snap = await write_nav_snapshot(target_date=today, force=force_write)
        if snap.get("skipped_write"):
            # 2026-09-27 council audit: write_nav_snapshot() itself
            # decided the recompute is understated (no last-known-good
            # for at least one leg) and skipped the upsert to avoid
            # permanently persisting a wrong number. Pop the latch (same
            # recovery path the exception branch below already uses) so
            # the next 30s poll retries instead of considering today
            # done with no row written at all.
            logger.warning(
                f"Background[cron]: NAV snapshot SKIPPED (understated) for "
                f"{today.isoformat()} — will retry next poll"
            )
            # Once-per-day audit event (not once-per-30s-retry) — a
            # permanently-broken account (e.g. an expired login with no
            # LKG anywhere) would otherwise retry silently ~30 times an
            # hour after 23:45 with zero operator-visible record that
            # NAV history has a gap for today. Guarded the same way the
            # once-per-day nav_done latch itself is (state key resets
            # naturally at IST date rollover since `today` changes).
            if state.get("nav_skip_noted") != today:
                state["nav_skip_noted"] = today
                try:
                    from backend.api.audit import write_audit_event
                    write_audit_event(
                        category="system.nav",
                        action="NAV_SNAPSHOT_SKIPPED",
                        actor_username="system",
                        actor_role="system",
                        target_type="nav_daily",
                        target_id=today.isoformat(),
                        summary=("understated: " + " | ".join(snap.get("understated") or []))[:1000],
                        status_code=200,
                    )
                except Exception:
                    pass
            state.pop("nav_done", None)
            return
        logger.info(
            f"Background[cron]: NAV snapshot ₹{snap['nav']:,.0f} for {today.isoformat()}"
        )
        await mark_done(NAV_KEY, today)
        try:
            from backend.api.audit import write_audit_event
            write_audit_event(
                category="system.nav",
                action="NAV_SNAPSHOT",
                actor_username="system",
                actor_role="system",
                target_type="nav_daily",
                target_id=today.isoformat(),
                summary=(f"₹{snap['nav']:,.0f} · cash=₹{snap.get('cash_total', 0):,.0f}"
                         f" · pos=₹{snap.get('positions_mtm', 0):,.0f}"
                         f" · hold=₹{snap.get('holdings_mtm', 0):,.0f}")[:1000],
            )
        except Exception:
            pass
    except Exception as exc:
        logger.warning(f"Background[cron]: NAV snapshot failed: {exc}")
        state.pop("nav_done", None)  # allow retry next poll
        try:
            from backend.api.audit import write_audit_event
            write_audit_event(
                category="system.nav",
                action="NAV_SNAPSHOT_FAILED",
                actor_username="system",
                actor_role="system",
                target_type="nav_daily",
                target_id=today.isoformat(),
                summary=f"compute failed: {exc}"[:1000],
                status_code=500,
            )
        except Exception:
            pass


async def _strategy_snapshot_notional_by_id(
    s, strategy_ids: list[int],
) -> dict[int, float]:
    """One GROUP BY query for open notional across ALL active strategies
    at once — replaces the old per-strategy SELECT inside the snapshot
    loop (2026-10 audit fix: N+1 query consolidation). Returns a dict
    keyed by strategy_id; a strategy with no open lots simply has no
    entry (caller treats a missing key as 0.0)."""
    from backend.api.models import StrategyLot
    from sqlalchemy import select as _select, func as _func

    if not strategy_ids:
        return {}
    rows = (await s.execute(
        _select(
            StrategyLot.strategy_id,
            _func.sum(StrategyLot.remaining_qty * StrategyLot.open_price),
        )
        .where(StrategyLot.strategy_id.in_(strategy_ids),
               StrategyLot.remaining_qty > 0)
        .group_by(StrategyLot.strategy_id)
    )).all()
    return {int(sid): float(total or 0.0) for sid, total in rows}


async def _strategy_snapshot_algo_pnl_fallback_by_id(
    s, strategy_ids: list[int], open_states: tuple[str, ...],
) -> dict[int, float]:
    """One GROUP BY query for the AlgoOrder.pnl SUM fallback (used when a
    strategy has no ledger entries, or the LTP-marked unrealised feed is
    unavailable) across ALL active strategies at once — same N+1
    consolidation as `_strategy_snapshot_notional_by_id`.

    Defensive try/except (2026-10 audit finding, out of this fix's
    scope to resolve fully): `AlgoOrder` has NO `pnl` column on the
    current model (verified via introspection — `hasattr(AlgoOrder,
    'pnl')` is False). The ORIGINAL per-strategy query this replaces
    referenced the same nonexistent attribute and relied on each
    strategy's own try/except in the caller's loop to swallow the
    resulting AttributeError — silently skipping the INSERT entirely
    for every strategy that hit this branch (open_lots_count == 0, or
    the LTP mark-to-market returned None), for as long as this task has
    run. Hoisting the query to ONE call before the per-strategy loop
    (this fix's whole point) would otherwise turn that into a single
    failure that aborts the ENTIRE snapshot cycle for every strategy —
    a regression. Catching here degrades to the same "fallback
    unavailable, treat as 0.0" outcome per strategy, but — unlike the
    original — still lets the rest of the snapshot (realised_pnl,
    open_lots_count, notional) get written instead of silently writing
    nothing. The underlying gap (AlgoOrder has no live P&L field;
    `routes/strategies.py` references the same nonexistent column) is a
    separate, pre-existing defect flagged for its own fix.
    """
    from backend.api.models import AlgoOrder
    from sqlalchemy import select as _select, func as _func

    if not strategy_ids:
        return {}
    try:
        rows = (await s.execute(
            _select(AlgoOrder.strategy_id, _func.sum(AlgoOrder.pnl))
            .where(AlgoOrder.strategy_id.in_(strategy_ids),
                   AlgoOrder.status.in_(open_states))
            .group_by(AlgoOrder.strategy_id)
        )).all()
        return {int(sid): float(total or 0.0) for sid, total in rows}
    except Exception as exc:
        logger.warning(
            f"strategy_snapshot: AlgoOrder.pnl fallback query failed "
            f"(pre-existing — AlgoOrder has no pnl column): {exc}"
        )
        return {}


async def _run_strategy_snapshot_once(state: dict) -> None:
    """Write per-strategy snapshots at 15:45 IST if not already done today.

    2026-10 audit fix: this was duplicated near-verbatim in
    `_task_strategy_snapshot` (an unscheduled, dead standalone-loop
    task superseded by `_task_post_market_cron` calling this function —
    removed in the same fix). The per-strategy notional and
    AlgoOrder.pnl-fallback SELECTs (2 extra DB round-trips × N active
    strategies) are now each ONE grouped query evaluated before the
    loop. `compute_strategy_pnl` / `compute_unrealised_marked_to_ltp`
    stay per-strategy calls — they're shared with the single-strategy
    detail view (`routes/strategies.py`) and the latter does a
    ticker/broker LTP lookup that doesn't reduce to a single SQL
    aggregate — so this is a partial, not full, N+1 elimination.
    """
    now   = timestamp_indian()
    today = now.date()
    if state.get("strategy_done") == today:
        return
    if now.time() < _mt.nse_snapshot_time():
        return
    state["strategy_done"] = today
    try:
        from backend.api.database import async_session as _async_session
        from backend.api.models import Strategy, StrategySnapshot
        from backend.api.algo.lot_ledger import (
            compute_strategy_pnl, compute_unrealised_marked_to_ltp,
        )
        from sqlalchemy import select as _select
        from sqlalchemy.dialects.postgresql import insert as pg_insert

        async with _async_session() as s:
            strategies = (await s.execute(
                _select(Strategy).where(Strategy.is_active.is_(True))
            )).scalars().all()
            today_ist = timestamp_indian().date()
            written = 0
            _open_states = ("OPEN", "CHASING", "PENDING")
            _strategy_ids = [strat.id for strat in strategies]
            _notional_by_id = await _strategy_snapshot_notional_by_id(s, _strategy_ids)
            _algo_pnl_fallback_by_id = await _strategy_snapshot_algo_pnl_fallback_by_id(
                s, _strategy_ids, _open_states,
            )
            for strat in strategies:
                try:
                    pnl = await compute_strategy_pnl(s, strat.id)
                    notional = _notional_by_id.get(strat.id, 0.0)
                    if pnl["open_lots_count"] > 0:
                        mtm = await compute_unrealised_marked_to_ltp(s, strat.id)
                        unrealised = (
                            mtm if mtm is not None
                            else _algo_pnl_fallback_by_id.get(strat.id, 0.0)
                        )
                    else:
                        unrealised = _algo_pnl_fallback_by_id.get(strat.id, 0.0)
                    stmt = pg_insert(StrategySnapshot).values(
                        strategy_id=strat.id,
                        as_of_date=today_ist,
                        open_lots_count=pnl["open_lots_count"],
                        open_notional=float(notional or 0.0),
                        realised_pnl=pnl["realised_pnl"],
                        unrealised_pnl=float(unrealised or 0.0),
                    ).on_conflict_do_update(
                        index_elements=["strategy_id", "as_of_date"],
                        set_=dict(
                            open_lots_count=pnl["open_lots_count"],
                            open_notional=float(notional or 0.0),
                            realised_pnl=pnl["realised_pnl"],
                            unrealised_pnl=float(unrealised or 0.0),
                        ),
                    )
                    await s.execute(stmt)
                    written += 1
                except Exception as exc:
                    logger.warning(
                        f"strategy_snapshot[cron]: failed for strategy "
                        f"{strat.slug!r} (id={strat.id}): {exc}"
                    )
            await s.commit()
        logger.info(
            f"Background[cron]: strategy snapshot wrote {written} rows "
            f"for {today_ist.isoformat()}"
        )
    except Exception as exc:
        logger.warning(f"Background[cron]: strategy snapshot failed: {exc}")
        state.pop("strategy_done", None)  # allow retry next poll


async def _run_monthly_statement_once(state: dict) -> None:
    """Process any unsent LP monthly statements at 02:00 IST if not already done today."""
    from datetime import date as _date
    from sqlalchemy import select as _select
    from backend.api.database import async_session as _async_session
    from backend.api.models import MonthlyStatement, User
    from backend.shared.helpers.utils import is_enabled

    now   = timestamp_indian()
    today = now.date()
    if state.get("monthly_done") == today:
        return
    if now.time() < dtime(2, 0):
        return
    state["monthly_done"] = today

    if not is_enabled("mail"):
        logger.info("Background[cron]: monthly statement — mail capability off, skipping")
        return
    from backend.shared.helpers.settings import get_bool as _get_bool
    if not _get_bool("notifications.monthly_statement_email", False):
        logger.info("Background[cron]: monthly statement — setting opt-in off, skipping")
        return

    today_ist = timestamp_indian().date()
    first_of_this_month = _date(today_ist.year, today_ist.month, 1)
    prior_period_end = first_of_this_month - timedelta(days=1)
    period_year  = prior_period_end.year
    period_month = prior_period_end.month

    try:
        async with _async_session() as s:
            eligible = (await s.execute(
                _select(User).where(
                    User.is_active.is_(True),
                    User.share_pct > 0,
                    User.email.is_not(None),
                    User.email != "",
                )
            )).scalars().all()
            already_sent = (await s.execute(
                _select(MonthlyStatement.user_id).where(
                    MonthlyStatement.period_year  == period_year,
                    MonthlyStatement.period_month == period_month,
                )
            )).scalars().all()
        sent_ids = set(already_sent)
        pending = [u for u in eligible if u.id not in sent_ids]
        if not pending:
            logger.info(
                f"Background[cron]: monthly statement nothing to send for "
                f"{period_year}-{period_month:02d} (eligible={len(eligible)})"
            )
            return
        logger.info(
            f"Background[cron]: monthly statement processing {len(pending)} LPs "
            f"for {period_year}-{period_month:02d}"
        )
        sent_ok = 0
        for user in pending:
            await _send_one_monthly_statement(user, period_year, period_month)
            sent_ok += 1
            await asyncio.sleep(1)
        logger.info(f"Background[cron]: monthly statement done ({sent_ok}/{len(pending)} sent)")
    except Exception as exc:
        logger.warning(f"Background[cron]: monthly statement cycle failed: {exc}")
        state.pop("monthly_done", None)  # allow retry next poll


async def _run_late_night_once(state: dict) -> None:
    """Nightly cleanup at 02:30 IST — prune expired app_messages rows."""
    now   = timestamp_indian()
    today = now.date()
    if state.get("late_night_done") == today:
        return
    # Window: [02:30, 04:00) IST to avoid a daytime restart re-firing.
    if not (dtime(2, 30) <= now.time() < dtime(4, 0)):
        return
    state["late_night_done"] = today
    try:
        from backend.api.database import async_session as _async_session
        from sqlalchemy import text as _text
        async with _async_session() as s:
            result = await s.execute(_text(
                "DELETE FROM app_messages WHERE retain_until IS NOT NULL AND retain_until <= :today"
            ), {"today": today})
            await s.commit()
            deleted = result.rowcount
        if deleted:
            logger.info(f"Background[cron]: pruned {deleted} expired app_messages rows")
    except Exception as exc:
        logger.warning(f"Background[cron]: app_messages cleanup failed: {exc}")
        state.pop("late_night_done", None)  # allow retry next poll


async def _task_post_market_cron(state: dict) -> None:
    """Single post-market orchestrator replacing four individual nightly tasks.

    Replaces: _task_close, _task_nav_compute, _task_strategy_snapshot,
              _task_monthly_statement.  Also adds late-night app_messages
              pruning (_run_late_night_once).

    Each slot fires once per IST calendar day when its target wall-clock
    time passes. State is keyed on date so each slot auto-resets at
    midnight and remains idempotent across supervisor restarts.

    Poll cadence: 30 s (same as _task_daily_snapshot / _task_market_lifecycle).
    """
    _CRON_POLL_S = 30

    while True:
        await asyncio.sleep(_CRON_POLL_S)
        from backend.shared.helpers.utils import is_engine_idle
        if is_engine_idle():
            continue
        await _run_nav_compute_once(state)  # first: the close summary's 45s fetches must not push NAV past midnight
        await _run_close_once(state)
        await _run_strategy_snapshot_once(state)
        await _run_monthly_statement_once(state)
        await _run_late_night_once(state)
