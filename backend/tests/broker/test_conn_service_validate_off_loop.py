"""The validating credential probe (`_resolve_kite_creds(validate=True)`:
profile() / TOTP login) must never run on the conn-service event loop."""
from __future__ import annotations

import threading
from unittest.mock import MagicMock, patch

import pytest

from backend.brokers.service import app as svc


def _ticker(swaps=0):
    t = MagicMock()
    t.swaps_since.return_value = swaps
    t.current_account.return_value = "CUR"
    t.is_account_in_failover_cooloff.return_value = False
    t.restart_with_account.return_value = True
    return t


@pytest.mark.asyncio
async def test_failover_validation_runs_in_worker_thread_and_swaps_on_loop():
    main = threading.get_ident()
    seen = []

    def resolve(acct, validate=False):
        seen.append((acct, validate, threading.get_ident()))
        return ("k", "t") if acct == "B" else (None, None)

    tk = _ticker()
    with patch.object(svc, "_kite_failover_list", return_value=["A", "B", "C"]), \
            patch.object(svc, "_is_login_cooling_off", return_value=False), \
            patch.object(svc, "_resolve_kite_creds", side_effect=resolve), \
            patch.object(svc, "_write_ticker_swap_audit"):
        ok = await svc._attempt_failover_swap_async(tk, MagicMock(), 300)
    assert ok is True
    # A fails, B succeeds, C never probed (stops at first live token)
    assert [(a, v) for a, v, _ in seen] == [("A", True), ("B", True)]
    assert all(tid != main for _, _, tid in seen)
    tk.restart_with_account.assert_called_once_with("k", "t", "B")


@pytest.mark.asyncio
async def test_failover_within_cooldown_does_not_validate():
    tk = _ticker(swaps=1)
    tk.last_swap_at.return_value = None
    with patch.object(svc, "_resolve_kite_creds") as res:
        assert await svc._attempt_failover_swap_async(tk, MagicMock(), 300) is True
    res.assert_not_called()
    tk.restart_with_account.assert_not_called()


@pytest.mark.asyncio
async def test_failover_all_dead_skips_cycle_without_swap():
    tk = _ticker()
    with patch.object(svc, "_kite_failover_list", return_value=["A"]), \
            patch.object(svc, "_is_login_cooling_off", return_value=False), \
            patch.object(svc, "_resolve_kite_creds", return_value=(None, None)):
        assert await svc._attempt_failover_swap_async(tk, MagicMock(), 300) is True  # unchanged: skip cycle
    tk.restart_with_account.assert_not_called()


@pytest.mark.asyncio
async def test_morning_preresolve_runs_off_loop_and_skips_when_started():
    main = threading.get_ident()
    tids = []

    def pick(validate=False):
        tids.append((validate, threading.get_ident()))
        return ("k", "t", "A")

    tk = MagicMock()
    tk.status.return_value = {"started": False}
    with patch("backend.brokers.kite_ticker.get_ticker", return_value=tk), \
            patch.object(svc, "_pick_kite_account", side_effect=pick):
        assert await svc._preresolve_morning_creds() == ("k", "t", "A")
        assert tids[0][0] is True and tids[0][1] != main
        tk.status.return_value = {"started": True}
        assert await svc._preresolve_morning_creds() is None
    assert len(tids) == 1


def test_restart_uses_preresolved_creds_without_inline_validation():
    tk = MagicMock()
    tk.status.return_value = {"started": False}
    tk._tick_buffer = object()
    with patch("backend.brokers.kite_ticker.get_ticker", return_value=tk), \
            patch.object(svc, "_pick_kite_account") as pick:
        import asyncio

        async def run():
            svc._restart_ticker_for_new_day(("k", "t", "ACCT"))
        asyncio.run(run())
    pick.assert_not_called()
    tk.restart.assert_called_once_with("k", "t", account="ACCT")
