"""One-iteration behaviour tests for the split background tasks that do real
work per wake (statements, hedge-proxy regression, perf snapshot, session
guard, broker fetch), using fakes for DB / broker / clock.

Not covered here (need a frozen exchange clock + full broker/DB harness):
`_task_performance`'s body and `_task_sparkline_warm`'s segment-boundary
firing — see the report / NOTE in test_sparkline_warm_startup below.
"""
from __future__ import annotations

import asyncio
import json
from contextlib import asynccontextmanager
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import pandas as pd
import pytest

from backend.api.background_tasks import (
    data_refresh, perf_refresh, perf_snapshot, post_market, session_cycle,
    warm_tasks,
)


def fake_sleep(limit: int, calls: list):
    async def _sleep(delay=0, *a, **k):
        calls.append(delay)
        if len(calls) >= limit:
            raise asyncio.CancelledError()
    return _sleep


def session_factory(sess):
    @asynccontextmanager
    async def _cm():
        yield sess
    return MagicMock(side_effect=lambda: _cm())


def result(rows):
    r = MagicMock()
    r.scalars.return_value.all.return_value = rows
    return r


# ── _send_one_monthly_statement ─────────────────────────────────────────────


def _stmt_patches(compute, send_ok=(True, "ok"), commit_exc=None):
    sess = MagicMock()
    sess.add = MagicMock()
    sess.commit = AsyncMock(side_effect=commit_exc)
    data = SimpleNamespace(period_start=datetime(2026, 11, 1))
    return sess, [
        patch("backend.api.algo.investor_statement.compute_statement",
              AsyncMock(return_value=data if compute else None)),
        patch("backend.api.algo.investor_statement.render_statement_pdf",
              MagicMock(return_value=b"%PDF")),
        patch("backend.shared.helpers.mail_utils.send_email",
              MagicMock(return_value=send_ok)),
        patch("backend.api.database.async_session", session_factory(sess)),
        patch.object(post_market, "_monthly_statement_html", return_value="<p/>"),
        patch.object(post_market, "_bg_statement_audit"),
    ]


async def _send(compute=True, **kw):
    sess, ps = _stmt_patches(compute, **kw)
    user = SimpleNamespace(id=5, email="lp@x.in", display_name="LP", username="lp")
    from contextlib import ExitStack
    with ExitStack() as st:
        mocks = [st.enter_context(p) for p in ps]
        await post_market._send_one_monthly_statement(user, 2026, 11)
    return sess, mocks[-1]


@pytest.mark.asyncio
async def test_monthly_statement_success_records_sent_row_and_audits():
    sess, audit = await _send()
    row = sess.add.call_args.args[0]
    assert row.sent_at is not None and row.error is None
    assert row.recipients_json == ["lp@x.in"] and row.pdf_size_bytes == 4
    assert audit.call_args.args[3] is None            # error


@pytest.mark.asyncio
async def test_monthly_statement_no_nav_data_records_error_row():
    sess, audit = await _send(compute=False)
    row = sess.add.call_args.args[0]
    assert row.sent_at is None and row.error == "No NAV data for this period"


@pytest.mark.asyncio
async def test_monthly_statement_smtp_failure_recorded_not_raised():
    sess, _ = await _send(send_ok=(False, "relay denied"))
    assert sess.add.call_args.args[0].error == "SMTP: relay denied"


@pytest.mark.asyncio
@pytest.mark.parametrize("exc", ["integrity", "generic"])
async def test_monthly_statement_row_insert_failure_is_swallowed(exc):
    from sqlalchemy.exc import IntegrityError
    e = IntegrityError("s", {}, Exception("dup")) if exc == "integrity" else RuntimeError("db")
    sess, audit = await _send(commit_exc=e)
    sess.commit.assert_awaited_once()
    audit.assert_called_once()                         # audit still written


# ── _task_monthly_statement loop ───────────────────────────────────────────


async def _run_statement_loop(*, mail=True, opt_in=True, users=(), sent_ids=(), sleeps=2,
                              db_exc=None):
    calls: list = []
    sess = MagicMock()
    if db_exc:
        sess.execute = AsyncMock(side_effect=db_exc)
    else:
        sess.execute = AsyncMock(side_effect=[result(list(users)), result(list(sent_ids))])
    send = AsyncMock()
    with patch.object(asyncio, "sleep", fake_sleep(sleeps, calls)), \
            patch("backend.shared.helpers.utils.is_enabled", return_value=mail), \
            patch("backend.shared.helpers.settings.get_bool", return_value=opt_in), \
            patch("backend.api.database.async_session", session_factory(sess)), \
            patch.object(post_market, "_send_one_monthly_statement", send):
        with pytest.raises(asyncio.CancelledError):
            await post_market._task_monthly_statement()
    return send, sess, calls


@pytest.mark.asyncio
async def test_statement_loop_sends_each_pending_lp_once_and_paces():
    u1, u2, u3 = (SimpleNamespace(id=i) for i in (1, 2, 3))
    # wake(1) -> send u1,u3 with a 1s pace each (2,3) -> next wake cancels (4)
    send, sess, calls = await _run_statement_loop(
        users=[u1, u2, u3], sent_ids=[2], sleeps=4)
    assert [c.args[0].id for c in send.await_args_list] == [1, 3]
    assert calls[1:3] == [1, 1]


@pytest.mark.asyncio
async def test_statement_loop_skips_when_mail_off_or_opt_in_off():
    for kw in ({"mail": False}, {"opt_in": False}):
        send, sess, _ = await _run_statement_loop(users=[SimpleNamespace(id=1)], **kw)
        send.assert_not_awaited()
        sess.execute.assert_not_awaited()


@pytest.mark.asyncio
async def test_statement_loop_survives_db_failure_and_sends_nothing():
    send, _s, calls = await _run_statement_loop(db_exc=RuntimeError("db down"))
    send.assert_not_awaited()
    assert len(calls) == 2                             # looped to the next wake


@pytest.mark.asyncio
async def test_statement_loop_nothing_pending_sends_nothing():
    send, *_ = await _run_statement_loop(users=[SimpleNamespace(id=1)], sent_ids=[1])
    send.assert_not_awaited()


# ── _task_hedge_proxy_regression ───────────────────────────────────────────


def _proxy(i, regressed_at=None):
    return SimpleNamespace(id=i, proxy_symbol=f"P{i}", target_root=f"T{i}",
                           regression_at=regressed_at, is_active=True)


async def _run_regression(rows, compute, *, enabled=True, sleeps, load_exc=None,
                          broker_exc=None, db_rows=None):
    calls: list = []
    read = MagicMock()
    read.execute = AsyncMock(side_effect=load_exc) if load_exc else \
        AsyncMock(return_value=result(rows))
    write = MagicMock()
    db_rows = db_rows or {}
    write.get = AsyncMock(side_effect=lambda _m, i: db_rows.get(i))
    write.commit = AsyncMock()
    sessions = iter([read, write])

    @asynccontextmanager
    async def _cm():
        yield next(sessions)

    def _bool(key, default=True):
        return enabled
    with patch.object(asyncio, "sleep", fake_sleep(sleeps, calls)), \
            patch("backend.api.database.async_session", MagicMock(side_effect=lambda: _cm())), \
            patch("backend.shared.helpers.settings.get_bool", side_effect=_bool), \
            patch("backend.shared.helpers.settings.get_int", return_value=7), \
            patch("backend.brokers.registry.get_market_data_broker",
                  side_effect=broker_exc, return_value=MagicMock()), \
            patch("backend.api.routes.hedge_proxies._compute_regression", compute):
        with pytest.raises(asyncio.CancelledError):
            await data_refresh._task_hedge_proxy_regression()
    return write


@pytest.mark.asyncio
async def test_regression_computes_stale_rows_skips_fresh_and_writes_once():
    fresh = _proxy(1, datetime.now(timezone.utc))
    stale = _proxy(2)
    compute = MagicMock(return_value=(0.9, 0.8, 40, 0.2, 0.25))
    db = {2: SimpleNamespace(beta=None, regression_error="old")}
    # sleeps: startup(1) + row pace(2) + next-day wake(3, cancel)
    write = await _run_regression([fresh, stale], compute, sleeps=3, db_rows=db)
    compute.assert_called_once()
    assert compute.call_args.args[1:] == ("P2", "T2", 7)
    assert db[2].beta == 0.9 and db[2].regression_error is None
    write.commit.assert_awaited_once()


@pytest.mark.asyncio
async def test_regression_failure_stamps_error_and_loop_continues():
    compute = MagicMock(side_effect=RuntimeError("kite 429"))
    db = {1: SimpleNamespace(regression_error=None, regression_at=None)}
    write = await _run_regression([_proxy(1)], compute, sleeps=3, db_rows=db)
    assert db[1].regression_error.startswith("broker error: kite 429")
    assert db[1].regression_at is not None
    write.commit.assert_awaited_once()


@pytest.mark.asyncio
async def test_regression_too_few_bars_is_stamped_not_retried():
    compute = MagicMock(return_value=(None, None, 3, None, None))
    db = {1: SimpleNamespace(regression_error=None, regression_at=None)}
    await _run_regression([_proxy(1)], compute, sleeps=3, db_rows=db)
    assert "too few overlapping bars" in db[1].regression_error


@pytest.mark.asyncio
async def test_regression_disabled_setting_does_no_work():
    compute = MagicMock()
    write = await _run_regression([_proxy(1)], compute, enabled=False, sleeps=2)
    compute.assert_not_called()
    write.commit.assert_not_awaited()


@pytest.mark.asyncio
async def test_regression_survives_load_and_broker_failures():
    compute = MagicMock()
    await _run_regression([], compute, sleeps=2, load_exc=RuntimeError("db"))
    await _run_regression([], compute, sleeps=2, broker_exc=RuntimeError("no broker"))
    compute.assert_not_called()


# ── _task_perf_snapshot ────────────────────────────────────────────────────


def _snap_run(*, proc_rc=0, rows=("r1", "r2"), count=3, exec_exc=None, insert_exc=None):
    sess = MagicMock()
    sess.execute = AsyncMock(return_value=MagicMock(
        scalar_one=MagicMock(return_value=count)))
    sess.add_all = MagicMock()
    sess.commit = AsyncMock(side_effect=insert_exc)
    proc = MagicMock()
    proc.returncode = proc_rc
    proc.communicate = AsyncMock(return_value=(b"", b"boom"))
    fake_file = MagicMock()
    fake_file.stat.return_value.st_mtime = 1.0
    fake_file.read_text.return_value = json.dumps({"captured_at": "t"})
    return sess, proc, fake_file, list(rows)


async def _run_snapshot(sess, proc, fake_file, rows, *, runtime=False):
    calls: list = []
    spawn = AsyncMock(return_value=proc, side_effect=None)
    with patch.object(asyncio, "sleep", fake_sleep(3, calls)), \
            patch("backend.api.database.async_session", session_factory(sess)), \
            patch("backend.shared.helpers.settings.get_bool", return_value=runtime), \
            patch("backend.shared.helpers.settings.get_int", return_value=10), \
            patch("pathlib.Path.glob", return_value=[fake_file]), \
            patch.object(asyncio, "create_subprocess_exec", spawn), \
            patch.object(perf_snapshot, "_parse_perf_snapshot_rows", return_value=rows):
        with pytest.raises(asyncio.CancelledError):
            await perf_snapshot._task_perf_snapshot()
    return spawn


@pytest.mark.asyncio
async def test_perf_snapshot_nightly_cycle_inserts_rows_once():
    sess, proc, f, rows = _snap_run()
    spawn = await _run_snapshot(sess, proc, f, rows)
    spawn.assert_awaited_once()                        # static step only (runtime off)
    sess.add_all.assert_called_once_with(rows)
    sess.commit.assert_awaited_once()


@pytest.mark.asyncio
async def test_perf_snapshot_static_failure_skips_insert_and_loop_survives():
    sess, proc, f, rows = _snap_run(proc_rc=2)
    await _run_snapshot(sess, proc, f, rows)
    sess.add_all.assert_not_called()


@pytest.mark.asyncio
async def test_perf_snapshot_insert_error_is_contained():
    sess, proc, f, rows = _snap_run(insert_exc=RuntimeError("db full"))
    await _run_snapshot(sess, proc, f, rows)           # no exception beyond CancelledError
    sess.commit.assert_awaited_once()


# ── _session_guard ─────────────────────────────────────────────────────────

_SG_STEPS = ["_sg_recover_close_reset", "_sg_recover_nonmcx_close",
             "_sg_recover_nonmcx_snapshot", "_sg_recover_mcx_close",
             "_sg_recover_mcx_snapshot", "_sg_recover_ticker_connect"]


def _sg_patches(market_day=True, boom=None):
    ps = [patch("backend.api.helpers.exchange_clock._effective_gate_rows", return_value=[]),
          patch("backend.api.helpers.exchange_clock._is_market_day_today",
                return_value=market_day)]
    mocks = {}
    for name in _SG_STEPS:
        fn = getattr(session_cycle, name)
        cls = AsyncMock if asyncio.iscoroutinefunction(fn) else MagicMock
        m = cls(side_effect=RuntimeError("x") if name == boom else None)
        mocks[name] = m
        ps.append(patch.object(session_cycle, name, m))
    return ps, mocks


@pytest.mark.asyncio
@pytest.mark.parametrize("boom", [None, "_sg_recover_nonmcx_close", "_sg_recover_ticker_connect"])
async def test_session_guard_runs_every_recovery_step_once_even_if_one_fails(boom):
    from contextlib import ExitStack
    ps, mocks = _sg_patches(boom=boom)
    with ExitStack() as st:
        for p in ps:
            st.enter_context(p)
        await session_cycle._session_guard()
    for name, m in mocks.items():
        assert (m.await_count if isinstance(m, AsyncMock) else m.call_count) == 1, name


@pytest.mark.asyncio
async def test_session_guard_non_market_day_returns_after_recovery():
    from contextlib import ExitStack
    ps, mocks = _sg_patches(market_day=False)
    with ExitStack() as st:
        for p in ps:
            st.enter_context(p)
        assert await session_cycle._session_guard() is None


# ── _perf_fetch_all_broker_data ────────────────────────────────────────────


def _df(**cols):
    return pd.DataFrame(cols)


def _fetch_patches(*, hold=None, pos=None, marg=None, hold_exc=None):
    hold = hold if hold is not None else (_df(exchange=["NSE"], x=[1]), _df(s=[1]))
    pos = pos if pos is not None else (_df(exchange=["NFO"], x=[1]), _df(s=[2]))
    marg = marg if marg is not None else _df(m=[3])

    async def run(fn, *a, **k):
        r = fn(*a, **k)
        if isinstance(r, Exception):
            raise r
        return r
    return [
        patch.object(perf_refresh, "_run", run),
        patch.object(perf_refresh, "_fetch_holdings_direct",
                     lambda: hold_exc or hold),
        patch.object(perf_refresh, "_fetch_positions_direct", lambda: pos),
        patch.object(perf_refresh, "_fetch_margins_direct", lambda: marg),
        patch.object(perf_refresh, "_rebuild_holdings_summary", lambda df: _df(s=["H"])),
        patch.object(perf_refresh, "_rebuild_positions_summary", lambda df: _df(s=["P"])),
        patch.object(perf_refresh, "_apply_positions_margin_pct", lambda s, m: s),
        patch("backend.api.routes.holdings._override_stale_close_for_holdings", AsyncMock()),
        patch("backend.api.routes.holdings._pin_pending_open_holdings", MagicMock()),
        patch("backend.api.routes.positions._override_stale_close_from_snapshot", AsyncMock()),
        patch("backend.api.routes.positions._resolve_pending_open_exchanges", MagicMock(return_value=set())),
        patch("backend.api.routes.positions._pin_pending_open_rows", MagicMock()),
        patch("backend.api.helpers.snapshot_gate.prewarm_pending_open_segments", AsyncMock()),
    ]


@pytest.mark.asyncio
async def test_perf_fetch_all_returns_five_frames_serially():
    from contextlib import ExitStack
    with ExitStack() as st:
        for p in _fetch_patches():
            st.enter_context(p)
        h, hs, p_, ps, m = await perf_refresh._perf_fetch_all_broker_data()
    assert hs["s"].tolist() == ["H"] and ps["s"].tolist() == ["P"]
    assert not h.empty and not p_.empty and m["m"].tolist() == [3]


@pytest.mark.asyncio
async def test_perf_fetch_all_timeout_degrades_to_empty_frames():
    from contextlib import ExitStack

    async def slow(*a, **k):
        raise asyncio.TimeoutError()
    with ExitStack() as st:
        for p in _fetch_patches():
            st.enter_context(p)
        st.enter_context(patch.object(asyncio, "wait_for", slow))
        h, hs, p_, ps, m = await perf_refresh._perf_fetch_all_broker_data()
    assert h.empty and hs.empty and p_.empty and m.empty


@pytest.mark.asyncio
async def test_perf_fetch_all_override_failure_keeps_unmodified_summary():
    from contextlib import ExitStack
    with ExitStack() as st:
        for p in _fetch_patches(hold=(_df(exchange=["NSE"]), _df(s=["orig"]))):
            st.enter_context(p)
        st.enter_context(patch(
            "backend.api.routes.holdings._override_stale_close_for_holdings",
            AsyncMock(side_effect=RuntimeError("snapshot down"))))
        h, hs, *_ = await perf_refresh._perf_fetch_all_broker_data()
    assert hs["s"].tolist() == ["orig"]                # summary untouched on failure


# ── _task_sparkline_warm (startup path only) ───────────────────────────────


@pytest.mark.asyncio
async def test_sparkline_warm_does_not_warm_at_startup_and_sleeps_to_next_boundary():
    """NOTE: boundary firing needs a frozen clock + segment fixtures; the
    startup invariant (no cold-start warm: OOM guard) is covered here."""
    calls: list = []
    warm = AsyncMock()
    with patch.object(asyncio, "sleep", fake_sleep(1, calls)), \
            patch("backend.api.routes.quote.warm_sparkline_cache", warm):
        with pytest.raises(asyncio.CancelledError):
            await warm_tasks._task_sparkline_warm({})
    warm.assert_not_awaited()
    assert calls and calls[0] >= 1
