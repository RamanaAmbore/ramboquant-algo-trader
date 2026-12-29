"""The expiry after-close report is checked at close + 5 but reaches the operator
after the next morning's market status send. Fixed clocks; only the settings
store, the market status marker and the dispatch logger are faked."""
from datetime import date, datetime, timedelta, timezone
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch
from zoneinfo import ZoneInfo

import pytest

from backend.api.algo import event_agents, expiry_escalation
from backend.api.algo import expiry_report_hold as hold
from backend.api.algo import expiry_terminal_check as tc

IST = ZoneInfo("Asia/Kolkata")
MCX_KEY, NFO_KEY = hold.key_for("MCX"), hold.key_for("NFO")


def _ist(day, hh, mm, ss=0):
    return datetime(2026, 12, day, hh, mm, ss, tzinfo=IST).astimezone(timezone.utc)


def _row(i=1, exchange="MCX", sym="GOLD26DEC130000CE", status="UNFILLED"):
    return SimpleNamespace(id=i, status=status, symbol=sym, account="ZG0790", exchange=exchange,
                           transaction_type="SELL", quantity=2, filled_quantity=0)


def _resolver(exchange, day):
    hm = (23, 55) if exchange == "MCX" else (15, 30)
    return datetime(day.year, day.month, day.day, *hm, tzinfo=IST).astimezone(timezone.utc)


class _World:
    def __init__(self):
        self.store: dict[str, str] = {}
        self.marker: date | None = None
        self.records: list[dict] = []
        self.write_error: Exception | None = None

    async def write(self, key, value):
        if self.write_error:
            raise self.write_error
        self.store[key] = value

    async def marker_date(self):
        return self.marker

    def restart(self):
        expiry_escalation.reset_episodes()
        hold.reset_state()


@pytest.fixture
def world(monkeypatch):
    w = _World()
    w.restart()
    monkeypatch.setattr(hold, "_read", lambda key: w.store.get(key, ""))
    monkeypatch.setattr(hold, "_write", w.write)
    monkeypatch.setattr(hold, "_status_marker", w.marker_date)
    with patch("backend.shared.helpers.alert_utils._DISPATCH_LOGGER") as lg:
        lg.critical.side_effect = lambda msg, extra=None: w.records.append(extra)
        yield w
    w.restart()


async def _check(now, rows):
    async def _fetch(_now):
        return rows
    return await tc.expiry_terminal_check_once(now, fetch_rows=_fetch, close_resolver=_resolver)


async def _passes(*instants):
    for t in instants:
        await hold.deliver_due(t)


@pytest.mark.asyncio
async def test_midnight_check_holds_and_sends_nothing(world):
    assert await _check(_ist(29, 0, 0), [_row()]) == ["terminal:post:MCX"]
    assert world.records == [] and MCX_KEY in world.store
    assert "ZG0790" not in world.store[MCX_KEY]
    world.marker = date(2026, 12, 28)                    # yesterday's status is not this one
    await _passes(_ist(29, 0, 1), _ist(29, 5, 34), _ist(29, 5, 36))
    assert world.records == []


@pytest.mark.asyncio
async def test_delivered_on_the_pass_after_market_status_exactly_once(world):
    await _check(_ist(29, 0, 0), [_row()])
    world.marker = date(2026, 12, 29)
    await hold.deliver_due(_ist(29, 5, 35, 5))
    assert world.records == []                           # status record must drain first
    await hold.deliver_due(_ist(29, 5, 35, 35))
    assert len(world.records) == 1
    x = world.records[0]
    assert x["alert_event"] == "agent_close_hold" and x["action_required"] is True
    assert "left open at the close of Mon 28 Dec" in x["title"]
    assert "[UNFILLED]" in x["body"]
    await _passes(_ist(29, 5, 36), _ist(29, 6, 0), _ist(30, 6, 0))
    world.restart()
    await _passes(_ist(29, 7, 0), _ist(29, 7, 30))
    assert len(world.records) == 1


@pytest.mark.asyncio
async def test_survives_a_restart_and_the_window_does_not_hold_or_send_twice(world):
    await _check(_ist(29, 0, 0), [_row()])
    world.restart()
    assert await _check(_ist(29, 0, 10), [_row()]) == []
    assert world.records == []
    world.marker = date(2026, 12, 29)
    await _passes(_ist(29, 5, 36), _ist(29, 5, 37))
    assert len(world.records) == 1


@pytest.mark.asyncio
async def test_no_market_status_falls_back_shortly_after_0535(world):
    """Status failed, or its kill switch left the marker unwritten."""
    await _check(_ist(29, 0, 0), [_row()])
    await _passes(_ist(29, 0, 1), _ist(29, 5, 36), _ist(29, 5, 44))
    assert world.records == []
    await hold.deliver_due(_ist(29, 5, 45))
    assert len(world.records) == 1
    await hold.deliver_due(_ist(29, 5, 46))
    assert len(world.records) == 1


@pytest.mark.asyncio
async def test_app_down_in_the_morning_delivers_on_next_start_after_status_catchup(world):
    await _check(_ist(29, 0, 0), [_row()])
    world.restart()
    await hold.deliver_due(_ist(30, 11, 0))              # first pass: let catch-up run first
    assert world.records == []
    await hold.deliver_due(_ist(30, 11, 4))
    assert len(world.records) == 1
    assert "Mon 28 Dec" in world.records[0]["title"]


@pytest.mark.asyncio
async def test_holiday_and_weekend_follow_the_status_marker(world):
    # Friday 25 Dec 2026 is a holiday, 26 Dec a Saturday: status still marks them.
    world.marker = date(2026, 12, 25)
    await _check(_ist(25, 15, 36), [_row(exchange="NFO", sym="NIFTY")])
    await _passes(_ist(25, 15, 37), _ist(25, 23, 0), _ist(26, 5, 34))
    assert world.records == []                           # today's marker does not release NFO
    world.marker = date(2026, 12, 26)
    await _passes(_ist(26, 5, 36), _ist(26, 5, 37))
    assert len(world.records) == 1
    assert "Fri 25 Dec" in world.records[0]["title"]


@pytest.mark.asyncio
async def test_mcx_and_nfo_reports_are_both_delivered(world):
    await _check(_ist(28, 15, 36), [_row(exchange="NFO", sym="NIFTY")])
    await _check(_ist(29, 0, 0), [_row(2)])
    world.marker = date(2026, 12, 29)
    await _passes(_ist(29, 5, 36), _ist(29, 5, 37))
    titles = [r["title"] for r in world.records]
    assert sorted(t.split()[0] for t in titles) == ["MCX", "NFO"]

    # both reach every channel: the dedicated agent has no repeat gate or cooldown
    sends = []
    spec = event_agents.AGENT_CLOSE_HOLD_ALERT_AGENT
    agent = SimpleNamespace(**{**spec, "id": 1, "events": None})
    recs = [{"level": "CRITICAL", "tags": x["tags"], "logger": "backend.api.algo.events",
             "message": x["title"], "extra": x} for x in world.records]

    async def _send(ch, out, agent, rec=None):
        sends.append((ch["channel"], out[0]))
        return True
    with patch.object(event_agents, "_send_channel", _send):
        await event_agents.dispatch(recs, [agent])
    assert sorted(sends) == sorted((c, t) for c in ("email", "ntfy", "telegram") for t in titles)


@pytest.mark.asyncio
async def test_an_undelivered_older_report_is_sent_before_it_is_replaced(world):
    await _check(_ist(28, 0, 0), [_row()])               # 27 Dec close
    await _check(_ist(29, 0, 0), [_row(2)])
    assert [("Sun 27 Dec" in r["title"]) for r in world.records] == [True]


@pytest.mark.asyncio
@pytest.mark.parametrize("error", [RuntimeError("db down"), TimeoutError()])
async def test_persist_failure_sends_at_once(world, error):
    world.write_error = error
    assert await _check(_ist(29, 0, 0), [_row()]) == ["terminal:post:MCX"]
    assert len(world.records) == 1
    assert await _check(_ist(29, 0, 1), [_row()]) == []
    assert len(world.records) == 1


@pytest.mark.asyncio
async def test_failed_delivered_write_does_not_resend_and_is_retried(world):
    await _check(_ist(29, 0, 0), [_row()])
    world.marker = date(2026, 12, 29)
    await hold.deliver_due(_ist(29, 5, 36))
    world.write_error = RuntimeError("db down")
    await _passes(_ist(29, 5, 37), _ist(29, 5, 38))
    assert len(world.records) == 1
    world.write_error = None
    await hold.deliver_due(_ist(29, 5, 39))
    assert '"delivered": true' in world.store[MCX_KEY]
    assert len(world.records) == 1


@pytest.mark.asyncio
async def test_a_failed_send_is_kept_and_retried(world):
    await _check(_ist(29, 0, 0), [_row()])
    world.marker = date(2026, 12, 29)
    await hold.deliver_due(_ist(29, 5, 36))
    from backend.shared.helpers.alert_utils import _DISPATCH_LOGGER as lg   # the fake
    ok, lg.critical.side_effect = lg.critical.side_effect, RuntimeError("log pipeline down")
    await hold.deliver_due(_ist(29, 5, 37))
    assert '"delivered": false' in world.store[MCX_KEY] and world.records == []
    lg.critical.side_effect = ok
    await hold.deliver_due(_ist(29, 5, 38))
    assert len(world.records) == 1 and '"delivered": true' in world.store[MCX_KEY]


@pytest.mark.asyncio
async def test_no_open_legs_holds_and_sends_nothing(world):
    assert await _check(_ist(29, 0, 0), [_row(status="FILLED")]) == []
    world.marker = date(2026, 12, 29)
    await _passes(_ist(29, 5, 36), _ist(29, 6, 0))
    assert world.store == {} and world.records == []


@pytest.mark.asyncio
async def test_urgent_alert_stays_immediate(world):
    assert await _check(_ist(28, 23, 46), [_row()]) == ["terminal:urgent:MCX"]
    assert len(world.records) == 1 and world.store == {}


@pytest.mark.asyncio
async def test_the_check_time_log_line_does_not_page_through_error_agent(world):
    with patch.object(tc, "logger") as lg:
        await _check(_ist(29, 0, 0), [_row()])
    (msg,), kwargs = lg.error.call_args
    assert "[EXPIRY-TERMINAL]" in msg
    rec = {"level": "ERROR", "tags": ["error"], "message": msg, "extra": kwargs["extra"],
           "logger": "backend.api.algo.expiry_terminal_check"}
    agent = SimpleNamespace(**{**event_agents.ERROR_AGENT, "id": 9, "tier": "high"})
    assert event_agents._error_agent_self_alerted(agent, rec, [agent]) is True


def test_watch_loop_delivers_held_reports():
    from backend.api.background_tasks import expiry_watch
    with patch.object(hold, "deliver_due", new=AsyncMock()) as d, \
         patch.object(tc, "expiry_terminal_check_once", new=AsyncMock(side_effect=RuntimeError)):
        import asyncio
        asyncio.run(expiry_watch.expiry_watch_once())
    d.assert_awaited_once()


def test_store_keys_survive_the_settings_prune():
    from backend.shared.helpers.settings import _OWNED_OUTSIDE_SEEDS_PREFIXES
    assert MCX_KEY != NFO_KEY
    assert MCX_KEY.startswith(_OWNED_OUTSIDE_SEEDS_PREFIXES)
    assert timedelta(minutes=10) == hold.FALLBACK_DELAY
