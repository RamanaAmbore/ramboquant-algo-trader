"""#114 (G4): terminal escalation for expiry closes.

An urgent alert N minutes before the resolved close lists the close legs
still HELD / OPEN / UNFILLED / CANCEL_FAILED; a report after the close lists
the legs left open. Every time is an offset from the close passed in, so the
same assertions hold for a 23:55 and a 23:30 close.
"""
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from unittest.mock import patch
from zoneinfo import ZoneInfo

import pytest

from backend.api.algo import expiry_escalation
from backend.api.algo import expiry_terminal_check as tc
from backend.api.algo.expiry_cycle_offsets import OFFSETS, offset_minutes
from backend.tests.expiry_report_helpers import morning, patch_hold_store

IST = ZoneInfo("Asia/Kolkata")


def _close(hh, mm, day=31):
    return datetime(2026, 12, day, hh, mm, tzinfo=IST).astimezone(timezone.utc)


def _row(i, status, sym="GOLD26DEC130000CE", acct="ZG0790", side="SELL", qty=2, filled=0,
         exchange="MCX"):
    return SimpleNamespace(id=i, status=status, symbol=sym, account=acct, exchange=exchange,
                           transaction_type=side, quantity=qty, filled_quantity=filled)


@pytest.fixture(autouse=True)
def _fresh():
    expiry_escalation.reset_episodes()
    yield
    expiry_escalation.reset_episodes()


@pytest.fixture
def records(monkeypatch):
    patch_hold_store(monkeypatch)
    out = []
    with patch("backend.shared.helpers.alert_utils._DISPATCH_LOGGER") as lg:
        lg.critical.side_effect = lambda msg, extra=None: out.append(extra)
        yield out


def _resolver(close_hm):
    def _r(exchange, day):
        if exchange == "MCX":
            return datetime(day.year, day.month, day.day, *close_hm, tzinfo=IST).astimezone(timezone.utc)
        return datetime(day.year, day.month, day.day, 15, 30, tzinfo=IST).astimezone(timezone.utc)
    return _r


async def _run(now, rows, close_hm=(23, 55)):
    async def _fetch(_now):
        return rows
    sent = await tc.expiry_terminal_check_once(now, fetch_rows=_fetch, close_resolver=_resolver(close_hm))
    await morning()      # the post report is delivered next morning
    return sent


def test_offsets_are_defaults_and_clamped():
    assert offset_minutes("expiry.urgent_alert_before_close_min") == 10.0
    with patch("backend.shared.helpers.settings.get_float", return_value=999.0):
        assert offset_minutes("expiry.urgent_alert_before_close_min") == OFFSETS[
            "expiry.urgent_alert_before_close_min"][2]


@pytest.mark.parametrize("close_hm", [(23, 55), (23, 30), (17, 0)])
def test_phase_moves_with_the_close(close_hm):
    c = _close(*close_hm)
    assert tc.phase_for(c - timedelta(minutes=10, seconds=1), c) is None
    assert tc.phase_for(c - timedelta(minutes=10), c) == "urgent"
    assert tc.phase_for(c - timedelta(seconds=1), c) == "urgent"
    assert tc.phase_for(c, c) is None
    assert tc.phase_for(c + timedelta(minutes=5), c) == "post"
    assert tc.phase_for(c + timedelta(minutes=64, seconds=59), c) == "post"
    assert tc.phase_for(c + timedelta(minutes=65), c) is None


def test_open_legs_keeps_the_newest_row_per_leg():
    rows = [_row(1, "UNFILLED"), _row(2, "FILLED"),                       # re-staged, filled
            _row(3, "UNFILLED", sym="GOLDM26DEC130000PE"), _row(4, "HELD", sym="GOLDM26DEC130000PE"),
            _row(5, "CANCEL_FAILED", acct="ZJ6294"), _row(6, "OPEN", exchange="NFO", sym="NIFTY")]
    legs = tc.open_legs(rows, "MCX")
    assert [(r.id, r.status) for r in legs] == [(4, "HELD"), (5, "CANCEL_FAILED")]
    assert [r.id for r in tc.open_legs(rows, "NFO")] == [6]


@pytest.mark.asyncio
@pytest.mark.parametrize("close_hm", [(23, 55), (23, 30)])
async def test_urgent_alert_lists_statuses_once(records, close_hm):
    rows = [_row(1, "UNFILLED", qty=3, filled=1), _row(2, "HELD", sym="GOLDM26DEC130000PE")]
    now = _close(*close_hm) - timedelta(minutes=9)
    assert await _run(now, rows, close_hm) == ["terminal:urgent:MCX"]
    assert await _run(now + timedelta(seconds=30), rows, close_hm) == []
    assert len(records) == 1
    x = records[0]
    assert x["action_required"] is True and "10 min to close" in x["title"]
    assert "[UNFILLED]" in x["body"] and "[HELD]" in x["body"] and "2 of 3" in x["body"]
    assert "ZG0790" not in x["body"]


@pytest.mark.asyncio
async def test_nothing_before_the_window_and_nothing_when_all_filled(records):
    rows = [_row(1, "UNFILLED")]
    assert await _run(_close(23, 55) - timedelta(minutes=11), rows) == []
    assert await _run(_close(23, 55) - timedelta(minutes=5), [_row(1, "FILLED")]) == []
    assert records == []


@pytest.mark.asyncio
async def test_a_23_30_close_does_not_alert_at_the_winter_time(records):
    # 23:46 is T-9 for a 23:55 close but 16 minutes after a 23:30 close.
    now = _close(23, 46)
    assert await _run(now, [_row(1, "UNFILLED")], (23, 30)) == ["terminal:post:MCX"]
    assert "left open at the close" in records[0]["title"]


@pytest.mark.asyncio
async def test_post_close_report_after_midnight_uses_yesterdays_close(records):
    rows = [_row(1, "UNFILLED")]
    now = _close(23, 55) + timedelta(minutes=6)          # 00:01 on 1 Jan
    assert await _run(now, rows) == ["terminal:post:MCX"]
    assert await _run(now + timedelta(minutes=1), rows) == []
    assert len(records) == 1 and "devolved or assigned" in records[0]["body"]


@pytest.mark.asyncio
async def test_no_db_read_outside_a_window():
    calls = []

    async def _fetch(_now):
        calls.append(1)
        return []
    await tc.expiry_terminal_check_once(_close(12, 0), fetch_rows=_fetch,
                                        close_resolver=_resolver((23, 55)))
    assert calls == []


def test_watch_task_is_registered_and_uses_the_real_close_resolver():
    import inspect
    from backend.api import background
    from backend.api.background_tasks import expiry_watch
    # registered through the retained-task helper, not a bare asyncio.create_task
    assert "*_start_expiry_watch_tasks(_supervised)" in inspect.getsource(background.on_startup)
    assert 'spawn_retained(supervised(_task_expiry_watch, name="bg-expiry-watch")' in inspect.getsource(expiry_watch.start_tasks)
    assert "expiry_terminal_check_once" in inspect.getsource(expiry_watch.expiry_watch_once)
    assert "resolved_close_utc" in inspect.getsource(tc.expiry_terminal_check_once)  # #125


@pytest.mark.parametrize("exchange,bucket", [
    ("NSE", "NFO"), ("BSE", "NFO"), ("NFO", "NFO"), ("bfo", "NFO"),
    ("MCX", "MCX"), ("NCO", "MCX"), ("CDS", "MCX"), ("", "MCX"), (None, "MCX")])
def test_bucket_reads_the_exchange_registry(exchange, bucket):
    assert tc._bucket(exchange) == bucket
