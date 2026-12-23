"""ops_tasks: split out of backend/api/background.py (zero behaviour change).

See backend/api/background.py for the facade that re-exports every name."""

import asyncio
from datetime import datetime, timedelta, timezone
from backend.api.database import async_session
from backend.shared.helpers.date_time_utils import timestamp_indian
from backend.shared.helpers.utils import config
from backend.api.background_tasks.retention import _apply_retention
from backend.api.background_tasks._common import logger


async def _task_sim_cleanup() -> None:
    """
    Prune sim_iterations + their related sim_mode agent_events and
    mode='sim' algo_orders older than `simulator.iteration_retention_days`
    (default 30). Runs once daily at 03:00 IST (markets closed; sim is
    blocked during market hours anyway so no risk of touching active state).
    Setting `simulator.iteration_retention_days = 0` disables auto-purge.
    """
    from backend.api.database import async_session
    from backend.api.models import SimIteration, AgentEvent, AlgoOrder
    from backend.shared.helpers.settings import get_int
    from sqlalchemy import delete as sql_delete, and_

    async def _purge_once():
        days = get_int("simulator.iteration_retention_days", 30)
        if days <= 0:
            logger.info("Background: sim cleanup disabled (retention_days=0)")
            return
        cutoff = datetime.now(timezone.utc) - timedelta(days=days)
        try:
            async with async_session() as s:
                # Purge AlgoOrders + AgentEvents created BEFORE the cutoff
                # AND tagged with sim mode. Conservative: timestamp window
                # plus the mode/sim_mode predicate so we never touch a live
                # row even if its timestamp falls in the same window.
                ao = await s.execute(
                    sql_delete(AlgoOrder).where(
                        and_(AlgoOrder.mode == 'sim', AlgoOrder.created_at < cutoff)
                    )
                )
                ae = await s.execute(
                    sql_delete(AgentEvent).where(
                        and_(AgentEvent.sim_mode.is_(True), AgentEvent.timestamp < cutoff)
                    )
                )
                # Finally drop the SimIteration parent rows.
                si = await s.execute(
                    sql_delete(SimIteration).where(SimIteration.started_at < cutoff)
                )
                await s.commit()
                logger.info(
                    f"Background: sim cleanup purged "
                    f"{si.rowcount or 0} iterations, "
                    f"{ae.rowcount or 0} sim events, "
                    f"{ao.rowcount or 0} sim orders (older than {days} days)"
                )
        except Exception as e:
            logger.error(f"Background: sim cleanup failed: {e}")

    await asyncio.sleep(30)  # let the rest of startup settle first
    await _purge_once()

    while True:
        # Daily at 03:00 IST — well outside market hours.
        now = timestamp_indian()
        next_run = now.replace(hour=3, minute=0, second=0, microsecond=0)
        if now >= next_run:
            next_run += timedelta(days=1)
        sleep_s = (next_run - now).total_seconds()
        logger.info(f"Background: sim cleanup sleeping {sleep_s/3600:.1f}h until 03:00 IST")
        await asyncio.sleep(sleep_s)
        await _purge_once()


async def _task_mcp_audit_cleanup() -> None:
    """
    Purge mcp_audit rows older than `mcp.audit_retention_days`
    (default 90). Runs once daily at 03:15 IST — markets closed,
    sim cleanup has finished, low-contention window.

    Setting `mcp.audit_retention_days = 0` disables the purge so
    the table can grow indefinitely (useful while debugging a
    long-running incident — flip back to 90 once done).

    Forensic note: keeping 90 days covers a full quarter's worth
    of LLM-initiated actions which is enough for most compliance
    asks (Composer.trade keeps 1 year, IBKR 7 — a 90-day default
    is the lightweight equivalent for an Indian retail setup).
    """
    from backend.api.database import async_session
    from backend.shared.helpers.settings import get_int

    async def _purge_once():
        days = get_int("mcp.audit_retention_days", 90)
        if days <= 0:
            logger.info("Background: mcp_audit cleanup disabled (retention_days=0)")
            return
        try:
            async with async_session() as s:
                deleted = await _apply_retention(s, "mcp_audit", "created_at", days)
                await s.commit()
                logger.info(
                    f"Background: mcp_audit cleanup purged {deleted} rows older than {days} days"
                )
        except Exception as e:
            logger.error(f"Background: mcp_audit cleanup failed: {e}")

    await asyncio.sleep(45)  # let other startup tasks settle
    await _purge_once()

    while True:
        # Daily at 03:15 IST — 15 min after sim cleanup runs.
        now = timestamp_indian()
        next_run = now.replace(hour=3, minute=15, second=0, microsecond=0)
        if now >= next_run:
            next_run += timedelta(days=1)
        sleep_s = (next_run - now).total_seconds()
        logger.info(f"Background: mcp_audit cleanup sleeping {sleep_s/3600:.1f}h until 03:15 IST")
        await asyncio.sleep(sleep_s)
        await _purge_once()


def _visitor_report_send_telegram_today(weekday: int) -> bool:
    """True exactly once per week — operator: "the visitor alert should
    happen once in a week on weekend". `weekday` is Python's
    `date.weekday()` convention (Monday=0 ... Sunday=6). Sunday was
    chosen as the single firing day (end of the traffic week); the
    underlying daily report-write/upsert is unaffected by this gate —
    see `_task_visitor_log_daily`'s own call site comment."""
    return weekday == 6


async def _task_visitor_log_daily() -> None:
    """
    Parse the day's nginx access.log once per day at MCX close + 5 min
    (23:35 IST in US daylight saving, 00:00 otherwise). Reporting at end-of-trading-day
    aligns the visitor digest with the operator's mental model of a
    trading session rather than the UTC calendar day.

    Upserts visitor_log, writes a markdown report, and sends the
    summary block to Telegram (gated by is_enabled('telegram')).
    The task fires immediately on startup with a 60-second delay to let
    DB init complete, then sleeps until the next report time.
    """
    from backend.shared.helpers.utils import is_enabled

    await asyncio.sleep(60)  # let DB init settle

    async def _run_once(send_telegram: bool = True, target_date=None) -> None:
        from backend.shared.helpers.utils import is_enabled
        if not is_enabled('visitor_report'):
            return
        try:
            # Use `arun_daily` (the async variant) directly so the
            # call runs on this task's event loop — asyncpg's pool is
            # bound to this loop. The prior path `await _run(run_daily)`
            # offloaded to a worker thread which then created its own
            # loop via asyncio.run; the resulting connection was on a
            # different loop than the upsert futures expected, producing
            # the chronic "Future attached to a different loop" errors
            # py-spy + log review caught.
            from backend.scripts.visitor_report import arun_daily
            report_path = await arun_daily(target_date)
            logger.info(f"Background: visitor log report → {report_path}")

            branch = config.get("deploy_branch", "main")
            branch_tag = f" [{branch}]" if branch != "main" else ""

            if send_telegram:
                try:
                    # 2026-10 audit fix: `_alert_route()` (the old config-driven
                    # alert dispatcher) was deleted (commit 83dfd346) and
                    # this call site was missed. Routed through the
                    # log-record + event-agent pipeline
                    # (VISITOR_REPORT_AGENT, "telegram_info" channel —
                    # same dedicated RamboQuant-alerts channel the old
                    # `telegram: info` routing config used).
                    # 2026-10 plain-text reversal: `summary_for_telegram()`
                    # builds real HTML (<b> labels, &amp;/&lt;/&gt;
                    # entity-escaped values) — that was fine while
                    # Telegram used parse_mode=HTML, but with no parse
                    # mode it would show the literal tags/entities.
                    # `_summary_text()` is the pre-existing plain-text
                    # sibling (previously only "telegram fallback when
                    # the HTML build fails" — now the primary path here).
                    from backend.scripts.visitor_report import _summary_text
                    tg_body = _summary_text(report_path)
                    msg = f"Visitors{branch_tag}\n{tg_body}"
                    logger.info(
                        "[VISITOR-REPORT] %s", msg,
                        # "alert" added additively (2026-10-25 tag-unification)
                        # so VISITOR_REPORT_AGENT's condition (now
                        # tag="alert") matches.
                        # 2026-11-06 (operator SSOT instruction) — a
                        # literal process name, not a fake-agent lookup:
                        # no known trigger.
                        extra={"tags": ["visitor", "alert"], "alert_event": "visitor_report",
                               "title": "Visitor report", "body": msg,
                               "source_type": "process", "source_name": "Visitor report"},
                    )
                except Exception as tg_err:
                    logger.warning(f"Background: visitor log alert failed: {tg_err}")
            # Operator request (Jun 2026): visitor reports ship to the
            # RamboQuant alerts Telegram channel only — no email. The
            # full markdown report stays on disk at .log/visitors-<date>.md
            # for any audit needs.
        except Exception as e:
            logger.error(f"Background: visitor log daily run failed: {e}")

    # Startup catch-up — refresh the markdown report on disk so an
    # operator who SSHs in mid-day sees today's data. The Telegram
    # dispatch is SUPPRESSED here so every redeploy doesn't fire a
    # visitor alert (operator: "why every deployment is creating
    # visitor alert"). The Telegram dispatch happens only on the
    # scheduled run below.
    await _run_once(send_telegram=False)

    while True:
        # Daily at visitors.report_time_ist (default "auto" = MCX close
        # + 5 min, 23:35 or 00:00 IST, so the day's commodity-session
        # traffic is fully captured). Re-read the setting on every
        # iteration so live edits via /admin/settings take effect on the
        # next scheduling cycle.
        from backend.shared.helpers.settings import get_string
        time_str = get_string("visitors.report_time_ist", "auto")
        now = timestamp_indian()
        try:
            from backend.shared.helpers.date_time_utils import mcx_report_clock
            hh, mm = mcx_report_clock(time_str, now.date())
        except (ValueError, AttributeError) as parse_err:
            logger.warning(
                f"Background: visitor log report_time_ist={time_str!r} is "
                f"invalid ({parse_err}); falling back to MCX close + 5 min"
            )
            hh, mm = mcx_report_clock("auto", now.date())
        next_run = now.replace(hour=hh, minute=mm, second=0, microsecond=0)
        if now >= next_run:
            next_run += timedelta(days=1)
        sleep_s = (next_run - now).total_seconds()
        logger.info(
            f"Background: visitor log task sleeping {sleep_s/3600:.1f}h "
            f"until {hh:02d}:{mm:02d} IST"
        )
        await asyncio.sleep(sleep_s)
        # 2026-10-31 — operator: "the visitor alert should happen once
        # in a week on weekend". The underlying report (markdown on
        # disk + visitor_log upsert) still runs every day — it is real,
        # ongoing audit data, not alert noise, and the pre-existing
        # comment above already established that rationale. Only the
        # TELEGRAM send is now gated to once a week, via
        # `_visitor_report_send_telegram_today`. `next_run` (the real
        # fire instant, not a fresh `.now()` re-read that could have
        # drifted past midnight during the sleep above) decides the day.
        # A winter fire (MCX close 23:55 + 5 min = 00:00) lands on the next
        # calendar day; the report is for the session that just closed.
        _report_day = next_run.date() - timedelta(days=1) if next_run.hour == 0 else None
        await _run_once(
            send_telegram=_visitor_report_send_telegram_today((_report_day or next_run.date()).weekday()),
            target_date=_report_day,
        )


async def _task_broker_issue_daily() -> None:
    """Daily aggregation of broker_connection_events into broker_issue_daily."""
    import json as _json
    from sqlalchemy import text as _text

    _IST = timedelta(hours=5, minutes=30)

    async def _aggregate(target_date) -> None:
        async with async_session() as session:
            rows = (await session.execute(_text("""
                SELECT broker_id, account, event_type, COUNT(*) AS cnt
                FROM broker_connection_events
                WHERE event_type IN ('auth_fail','fetch_fail','circuit_open','rotation_detected')
                  AND event_ts::date = :target_date
                GROUP BY broker_id, account, event_type
            """), {"target_date": target_date})).fetchall()
            # pivot into {(broker_id, account): {event_type: count}}
            pivot: dict[tuple, dict] = {}
            for broker_id, account, event_type, cnt in rows:
                key = (broker_id, account)
                pivot.setdefault(key, {})
                pivot[key][event_type] = int(cnt)
            # upsert one row per (broker_id, account)
            for (broker_id, account), breakdown in pivot.items():
                total = sum(breakdown.values())
                await session.execute(_text("""
                    INSERT INTO broker_issue_daily
                        (broker_id, account, issue_date, issue_count, breakdown, updated_at)
                    VALUES (:broker_id, :account, :issue_date, :issue_count, CAST(:breakdown AS jsonb), now())
                    ON CONFLICT (broker_id, account, issue_date) DO UPDATE
                        SET issue_count = EXCLUDED.issue_count,
                            breakdown   = EXCLUDED.breakdown,
                            updated_at  = now()
                """), {
                    "broker_id": broker_id,
                    "account": account,
                    "issue_date": target_date,
                    "issue_count": total,
                    "breakdown": _json.dumps(breakdown),
                })
            await session.commit()
        logger.info("[BROKER-DAILY] Aggregated %d broker/account pairs for %s",
                    len(pivot), target_date)

    # Run once at startup for yesterday (catches missed runs after a restart)
    try:
        yesterday = (datetime.now(timezone.utc) + _IST - timedelta(days=1)).date()
        await _aggregate(yesterday)
    except Exception as _startup_err:
        logger.warning("[BROKER-DAILY] Startup catch-up failed: %s", _startup_err)

    # Then schedule daily at MCX close + 15 min (23:45 or 00:10 IST), for
    # the session date that just closed.
    from backend.shared.helpers.date_time_utils import mcx_close_time
    while True:
        now_ist = (datetime.now(timezone.utc) + _IST).replace(tzinfo=None)
        base = now_ist.date()
        target = session_day = None
        for day in (base - timedelta(days=1), base, base + timedelta(days=1)):
            cand = datetime.combine(day, mcx_close_time(day)) + timedelta(minutes=15)
            if cand > now_ist:
                target, session_day = cand, day
                break
        await asyncio.sleep((target - now_ist).total_seconds())
        today = session_day
        try:
            await _aggregate(today)
        except Exception as _nightly_err:
            logger.warning("[BROKER-DAILY] Nightly aggregation failed: %s", _nightly_err)


# ---------------------------------------------------------------------------
# Deploy-sync reconciliation — detects a dropped GitHub webhook delivery
# ---------------------------------------------------------------------------
#
# Incident (2026-09): a `main` push landed on GitHub but its webhook
# delivery never reached the server (dev/workshop pushes in the same
# window delivered fine) — prod silently ran a stale commit for ~4 hours
# until caught by manual verification. GitHub webhooks are at-least-once,
# not guaranteed, so there is no way to make delivery itself reliable;
# this task is the reconciliation safety net that detects a miss and
# alerts, rather than trying to prevent one. Alert-only by design — it
# never re-triggers `dispatch.sh` itself (a redeploy loop is a worse
# failure mode than a late human-remediated alert if the health check
# that would gate an auto-redeploy is itself what's broken).
#
# Manual fallback if this fires: `sudo -u www-data /etc/webhook/dispatch.sh
# refs/heads/<branch>` — exactly what the missed webhook delivery would
# have run. See docs/deployment.md "Known gap — webhook delivery is not
# guaranteed".

_DEPLOY_SYNC_STATE: dict = {}


_DEPLOY_SYNC_GRACE_SECONDS = 600  # 10 min — normal deploy build/restart headroom


def _deploy_sync_repo_root() -> "Path":
    """Repo root for this running process — four levels up from this file
    (backend/api/background_tasks/ops_tasks.py → background_tasks → api → backend → repo root)."""
    from pathlib import Path
    return Path(__file__).resolve().parents[3]


def _deploy_sync_local_branch(repo_root: "Path") -> str | None:
    """Currently checked-out branch name, or None on any git failure.

    `deploy.sh` always checks the server out onto a named branch
    (`git checkout -B "$BRANCH" "origin/$BRANCH"`), never detached HEAD,
    so this is a plain branch-name read on a real deploy target."""
    import subprocess
    try:
        out = subprocess.run(
            ["git", "-C", str(repo_root), "rev-parse", "--abbrev-ref", "HEAD"],
            capture_output=True, text=True, timeout=10,
        ).stdout.strip()
        return out or None
    except Exception:
        return None


def _deploy_sync_git_heads(repo_root: "Path", branch: str) -> tuple[str | None, str | None]:
    """Blocking subprocess pair: local HEAD SHA + origin/<branch> HEAD SHA.

    Either side is None on any failure (git missing, network timeout, no
    such remote branch, empty output, ...) — callers must never treat a
    fetch failure as a match (would clear a real divergence) or as a
    divergence (would false-alarm on a network hiccup)."""
    import os
    import subprocess

    env = dict(os.environ, GIT_TERMINAL_PROMPT="0")

    try:
        local = subprocess.run(
            ["git", "-C", str(repo_root), "rev-parse", "HEAD"],
            capture_output=True, text=True, timeout=10, env=env,
        ).stdout.strip()
        local_head = local or None
    except Exception:
        local_head = None

    try:
        out = subprocess.run(
            ["git", "-C", str(repo_root), "ls-remote", "origin", f"refs/heads/{branch}"],
            capture_output=True, text=True, timeout=10, env=env,
        ).stdout.strip()
        remote_head = out.split()[0] if out else None
    except Exception:
        remote_head = None

    return local_head, remote_head


def _deploy_sync_decision(
    local_head: str | None,
    remote_head: str | None,
    now: datetime,
    state: dict,
    grace_seconds: int = _DEPLOY_SYNC_GRACE_SECONDS,
) -> tuple[bool, dict]:
    """Pure decision logic — no subprocess, no I/O, fully unit-testable.

    `state` (persisted across ticks by the caller) carries:
      - diverged_since: datetime | None — when the CURRENT (local, remote)
        pair first started diverging
      - diverged_pair: tuple[str, str] | None — the pair currently being
        timed/alerted
      - alerted_pair: tuple[str, str] | None — the pair an alert has
        already fired for (suppresses repeat alerts for the same episode)

    Returns ``(should_alert, new_state)``. Never mutates `state` in place.

    Rules:
      - Either HEAD is None (git/network failure this tick): no alert,
        state carried forward UNCHANGED — a fetch failure must never look
        like a recovery (would clear a real divergence) or a fresh
        divergence (false alarm).
      - HEADs match: recovered — state cleared entirely.
      - New (local, remote) pair (first divergence, or remote moved again
        while still diverged): start the clock fresh, no alert this tick.
      - Same pair, still within grace window: no alert yet.
      - Same pair, past grace window, not yet alerted for this exact pair:
        alert fires once, pair recorded as alerted.
      - Same pair, already alerted: suppressed — no repeat spam every
        15-min tick for the same standing divergence.
    """
    if not local_head or not remote_head:
        return False, dict(state)

    if local_head == remote_head:
        return False, {"diverged_since": None, "diverged_pair": None, "alerted_pair": None}

    pair = (local_head, remote_head)
    if state.get("diverged_pair") != pair:
        return False, {"diverged_since": now, "diverged_pair": pair, "alerted_pair": None}

    diverged_since = state.get("diverged_since") or now
    elapsed = (now - diverged_since).total_seconds()
    if elapsed < grace_seconds:
        return False, {"diverged_since": diverged_since, "diverged_pair": pair,
                        "alerted_pair": state.get("alerted_pair")}

    if state.get("alerted_pair") == pair:
        return False, {"diverged_since": diverged_since, "diverged_pair": pair,
                        "alerted_pair": pair}

    return True, {"diverged_since": diverged_since, "diverged_pair": pair, "alerted_pair": pair}


async def _task_deploy_sync_check() -> None:
    """Every ~15 min: compare local HEAD against origin/<deploy_branch>'s
    HEAD for this process's OWN app root (no cross-environment SSH — prod
    checks main, dev checks its own branch, independently, in-process).

    If they diverge and the divergence persists past a 10-min grace window
    (avoids false-positives during a deploy's own normal build/restart
    time), fires one alert per divergence episode via the log-record +
    event-agent pipeline (`DEPLOY_SYNC_AGENT`, dedicated `telegram_deploy`
    channel). Alert-only; does not auto-redeploy. See module docstring
    above for the incident this guards against.

    Skips entirely (not just "no alert" — no comparison at all) when the
    locally checked-out branch doesn't match `deploy_branch` in
    backend_config.yaml — e.g. a developer running the API locally on
    `workshop` while the repo's `backend_config.yaml` still says
    `deploy_branch: main` would otherwise diverge from origin/main by
    construction and false-page the operator. A real deploy target's
    checkout always matches its own configured `deploy_branch` (`deploy.sh`
    writes both from the same `$BRANCH` value)."""
    await asyncio.sleep(120)  # startup settle — let the process finish booting

    while True:
        try:
            branch = str(config.get("deploy_branch", "main") or "main")
            repo_root = _deploy_sync_repo_root()
            loop = asyncio.get_running_loop()

            local_branch = await loop.run_in_executor(
                None, _deploy_sync_local_branch, repo_root,
            )
            if local_branch and local_branch != branch:
                logger.debug(
                    f"[DEPLOY-SYNC] local branch={local_branch!r} != "
                    f"deploy_branch={branch!r} — skipping (not a deploy target)"
                )
            else:
                local_head, remote_head = await loop.run_in_executor(
                    None, _deploy_sync_git_heads, repo_root, branch,
                )
                if not local_head or not remote_head:
                    logger.warning(
                        f"[DEPLOY-SYNC] could not resolve HEADs this tick "
                        f"(local={local_head!r} remote={remote_head!r})"
                    )
                else:
                    should_alert, new_state = _deploy_sync_decision(
                        local_head, remote_head, timestamp_indian(), _DEPLOY_SYNC_STATE,
                    )
                    _DEPLOY_SYNC_STATE.clear()
                    _DEPLOY_SYNC_STATE.update(new_state)

                    if should_alert:
                        # 2026-11 alert-identity audit fix — this used to
                        # append `{timestamp_display()}` on top of what the
                        # shared header (`format_notification_header()`/
                        # `dispatch_payload()`) already supplies. The body
                        # now carries only the actual message content.
                        message = (
                            f"Local HEAD {local_head[:8]} != origin/{branch} "
                            f"HEAD {remote_head[:8]} for longer than "
                            f"{_DEPLOY_SYNC_GRACE_SECONDS // 60} min — webhook "
                            f"delivery may have been missed. Manual fallback: "
                            f"sudo -u www-data /etc/webhook/dispatch.sh refs/heads/{branch}"
                        )
                        logger.warning(
                            f"[DEPLOY-SYNC] {message}",
                            # "alert" added additively (2026-10-25
                            # tag-unification) so DEPLOY_SYNC_AGENT's
                            # condition (now tag="alert") matches.
                            # 2026-11-06 (operator SSOT instruction) — a
                            # literal process name, not a fake-agent
                            # lookup: no known trigger.
                            extra={"tags": ["deploy", "alert"], "alert_event": "deploy_out_of_sync",
                                   "title": f"Deploy out of sync — {branch}", "body": message,
                                   "source_type": "process", "source_name": "Deploy sync"},
                        )
        except asyncio.CancelledError:
            raise
        except Exception as e:
            logger.warning(f"[DEPLOY-SYNC] iteration failed: {e}")

        await asyncio.sleep(15 * 60)
