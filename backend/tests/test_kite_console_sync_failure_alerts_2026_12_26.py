"""#109: Kite Console sync failure alerts (cool-off skip, end-of-run summary,
ledger / ingest failures named). Drives sync_account()/main() through a stubbed
scrape layer, exactly like TestConfirmedEmptyPnlFallback."""
from __future__ import annotations

import time
import types
from datetime import date
from unittest.mock import AsyncMock, MagicMock

import pytest

import scripts.kite_console_pnl_sync as mod
import scripts.kite_console_sync_alerts as al

S, E = date(2026, 12, 1), date(2026, 12, 26)


def _row(account="ZX1234"):
    return types.SimpleNamespace(account=account)


def _chunk(segment, report_type, *, err=None, raw=b"x"):
    return {"segment": segment, "report_type": report_type, "start": S, "end": E,
            "raw_bytes": None if err else raw, "scrape_error": err,
            "diagnostics": {} if err else None, "confirmed_empty": False}


@pytest.fixture
def alerts(monkeypatch, tmp_path):
    a = AsyncMock()
    monkeypatch.setattr(mod, "alert_critical", a)
    monkeypatch.setattr(al, "_STATE_PATH", str(tmp_path / "marker.json"))
    monkeypatch.setattr(mod, "build_console_secrets_blob", lambda *a, **k: {})
    monkeypatch.setattr(mod, "build_console_connection", lambda *a, **k: MagicMock())
    return a


def _stub_scrape(monkeypatch, result):
    monkeypatch.setattr(mod, "_console_login_and_scrape_sync", lambda *a, **k: result)


def _titles(a):
    return [c.args[0] for c in a.await_args_list]


@pytest.mark.asyncio
async def test_cooloff_alert_once_per_episode(monkeypatch, alerts):
    until = time.time() + 900
    res = {"login_ok": False, "login_failed": False, "chunks": [], "cooloff_until": until}
    _stub_scrape(monkeypatch, res)
    o1 = await mod.sync_account(_row(), plan={"derivatives": (S, E)})
    o2 = await mod.sync_account(_row(), plan={"derivatives": (S, E)})
    assert o1.reason == o2.reason == "login_cooling_off"
    assert alerts.await_count == 1  # second run, same episode: suppressed
    kw = alerts.await_args.kwargs
    assert kw["alert_event"] == "kite_console_sync_skipped"
    assert "P&L, trade and ledger were not synced" in kw["detail"]
    assert "ZX1234" not in alerts.await_args.args[1]
    # a new episode (new blocked_until) alerts again
    res["cooloff_until"] = until + 5000
    await mod.sync_account(_row(), plan={"derivatives": (S, E)})
    assert alerts.await_count == 2


@pytest.mark.asyncio
async def test_ledger_scrape_failure_is_named_and_alerted(monkeypatch, alerts):
    _stub_scrape(monkeypatch, {"login_ok": True, "login_failed": False, "chunks": [
        _chunk("all", "ledger", err="timeout")]})
    o = await mod.sync_account(_row(), plan={})
    assert "all/ledger" in alerts.await_args.args[0]
    assert o.ok is False and o.ok_tradebook_ledger is False
    assert o.failures[0]["report"] == "ledger"


@pytest.mark.asyncio
async def test_pnl_only_failure_still_alerts_and_is_in_summary(monkeypatch, alerts):
    _stub_scrape(monkeypatch, {"login_ok": True, "login_failed": False, "chunks": [
        _chunk("commodities", "pnl", err="nav timeout")]})
    o = await mod.sync_account(_row(), plan={"commodities": (S, E)})
    assert "commodities/pnl" in alerts.await_args.args[0]
    assert o.ok_tradebook_ledger is True and o.ok is False
    assert await al.send_sync_summary([o], alerts) is True


@pytest.mark.asyncio
async def test_ingest_exception_is_alerted_with_report_name(monkeypatch, alerts):
    _stub_scrape(monkeypatch, {"login_ok": True, "login_failed": False, "chunks": [
        _chunk("derivatives", "tradebook")]})
    monkeypatch.setattr(mod, "_ingest_one_report", AsyncMock(side_effect=RuntimeError("db down")))
    o = await mod.sync_account(_row(), plan={"derivatives": (S, E)})
    assert "derivatives/trade" in alerts.await_args.args[0]
    assert "db down" in alerts.await_args.kwargs["detail"]
    assert o.ok is False and o.failures[0]["report"] == "tradebook"


@pytest.mark.asyncio
async def test_summary_names_three_report_types_and_masked_accounts():
    a = AsyncMock()
    o1 = mod.SyncOutcome(account="ZX**34", ok=False, failures=[
        al.failure_entry("derivatives", "pnl", S, E, "scrape failed: boom"),
        al.failure_entry("derivatives", "tradebook", S, E, "validation failed: bad"),
        al.failure_entry("all", "ledger", S, E, "ingest failed: db"),
    ])
    o2 = mod.SyncOutcome(account="AB**99", ok=False, reason="login_cooling_off")
    o3 = mod.SyncOutcome(account="CD**00", ok=True)
    assert await al.send_sync_summary([o1, o2, o3], a) is True
    assert a.await_count == 1
    detail = a.await_args.kwargs["detail"]
    assert a.await_args.kwargs["alert_event"] == "kite_console_sync_summary"
    for needle in ("ZX**34", "AB**99", "P&L failed [derivatives 2026-12-01..2026-12-26]",
                   "trade failed", "ledger failed [all", "login cooling off"):
        assert needle in detail
    assert "CD**00" not in detail
    assert "2 account(s)" in a.await_args.args[0]


@pytest.mark.asyncio
async def test_partial_run_sends_no_summary():
    a = AsyncMock()
    bad = mod.SyncOutcome(account="ZX**34", ok=False)
    assert await al.send_sync_summary([bad], a, partial=True) is False
    a.assert_not_awaited()


@pytest.mark.asyncio
async def test_clean_run_sends_no_summary():
    a = AsyncMock()
    assert await al.send_sync_summary([mod.SyncOutcome(account="ZX**34", ok=True)], a) is False
    a.assert_not_awaited()


def _args(**kw):
    base = dict(mode="sync", account=None, segment=None, ledger_only=False, since=None,
                dry_run=False)
    base.update(kw)
    return types.SimpleNamespace(**base)


async def _run_main(monkeypatch, args, outcome):
    summary = AsyncMock()
    parser = MagicMock()
    parser.parse_args.return_value = args
    monkeypatch.setattr(mod, "_build_arg_parser", lambda: parser)
    monkeypatch.setattr(mod, "load_active_kite_accounts", AsyncMock(return_value=[_row()]))
    monkeypatch.setattr(mod, "resolve_combined_sync_plan", AsyncMock(return_value={
        "plan": {"derivatives": (S, E)}, "expiry_plan": {}, "mtd_plan": {}, "mtd_end": E}))
    monkeypatch.setattr(mod, "sync_account", AsyncMock(return_value=outcome))
    monkeypatch.setattr(mod, "send_sync_summary", summary)
    monkeypatch.setattr(mod, "_acquire_single_instance_lock", lambda *a, **k: True)
    monkeypatch.setattr(mod, "_advance_sync_mode_markers", AsyncMock())
    monkeypatch.setattr(mod, "check_pnl_duplicates_and_gaps", AsyncMock())
    import backend.api.background_tasks.pnl_sync_guard as g
    monkeypatch.setattr(g, "cli_session_roll_refusal", AsyncMock(return_value=None))
    await mod.main([])
    return summary


@pytest.mark.asyncio
async def test_main_sends_summary_on_full_run(monkeypatch):
    s = await _run_main(monkeypatch, _args(), mod.SyncOutcome(account="ZX**34", ok=False))
    assert s.await_count == 1 and s.await_args.kwargs["partial"] is False


@pytest.mark.asyncio
async def test_main_partial_and_dry_run_send_no_summary(monkeypatch):
    s = await _run_main(monkeypatch, _args(account=["ZX1234"]), mod.SyncOutcome(account="ZX**34", ok=False))
    assert s.await_args.kwargs["partial"] is True
    s = await _run_main(monkeypatch, _args(dry_run=True), mod.SyncOutcome(account="ZX**34", ok=False))
    assert s.await_count == 0
