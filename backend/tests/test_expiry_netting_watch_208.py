"""#208: legs netted at T-25 stop netting when the underlying moves a little.

A near-the-money leg nets only against its own mirror contract, so a book that
needs no close at T-25 can need two closes at T-2. The warning must go out
while a chase still fits. Both near-money bands are 0.1% as configured live.
The quantities are illustrative.

Drives the real one-minute trigger, scan and classifier; only the broker
reads, the settings reads, the agent state and the staging are replaced.
"""
from contextlib import contextmanager
from dataclasses import replace
from datetime import date, datetime, timedelta, timezone
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch
from zoneinfo import ZoneInfo

import pytest

from backend.api.algo import chase as _chase  # noqa: F401  (import order)
from backend.api.algo import expiry, expiry_escalation
from backend.api.algo import expiry_cycle_trigger as trig
from backend.api.algo import expiry_terminal_check as tc
from backend.api.algo.expiry import ExpiryEngine, FuturePosition, OptionPosition

IST = ZoneInfo("Asia/Kolkata")
DAY = date(2026, 12, 31)
CLOSE = datetime(2026, 12, 31, 23, 55, tzinfo=IST).astimezone(timezone.utc)
ACCT = "ZG0000"
CALL, PUT = "GOLD26DEC123000CE", "GOLD26DEC124500PE"


def _opt(strike, typ, qty):
    return OptionPosition(account=ACCT, tradingsymbol=f"GOLD26DEC{strike}{typ}", exchange="MCX",
                          instrument_type=typ, underlying="GOLD", strike=float(strike),
                          expiry=DAY, quantity=qty, product="NRML")


def _book():
    return [_opt(123000, "CE", -200), _opt(125000, "PE", -100), _opt(124500, "PE", -100)]


def _settings(values):
    def get_float(key, default=0.0):
        return values.get(key, default)
    return get_float


@contextmanager
def _bands(**extra):
    values = {"algo.expiry_ntm_buffer_pct": 0.1, "expiry.itm_buffer_pct": 0.1, **extra}
    with patch("backend.shared.helpers.settings.get_float", _settings(values)):
        yield


# ---- the reproduction -------------------------------------------------------

@pytest.mark.parametrize("spot,residual", [
    (124300.0, {}),
    (124440.0, {CALL: -100, PUT: -100}),
])
def test_the_pair_breaks_when_the_put_turns_near_the_money(spot, residual):
    with _bands():
        engine, legs = ExpiryEngine(), _book()
        for leg in legs:
            leg.underlying_ltp = spot
        engine.classify_prepared(legs, [])
    assert {p.tradingsymbol: p.residual_qty for p in legs if p.needs_close} == residual


# ---- the warning ------------------------------------------------------------

class _Replay:
    def __init__(self, book, futures=(), **settings):
        self.book, self.futures, self.settings = book, list(futures), settings
        self.spot = 0.0
        self.dispatch = MagicMock()
        self.run = AsyncMock(return_value={"MCX": 2})
        self.engine = None

    async def at(self, minutes_before_close: float, spot: float):
        self.spot = spot
        now = CLOSE - timedelta(minutes=minutes_before_close)
        agent = SimpleNamespace(id=1, slug="expiry-close-cycles", name="x",
                                status="active", trade_mode="live")
        state = SimpleNamespace(agents={"MCX": agent, "NFO": None}, halt=False, sim_active=False)

        def make_engine(a):
            self.engine = ExpiryEngine(agent_id=a.id, agent_slug=a.slug)
            return self.engine

        def ltps(_engine, _positions):
            return {"GOLD": self.spot}

        with _bands(**self.settings), \
             patch.object(ExpiryEngine, "_fetch_option_positions",
                          lambda _s: [replace(o) for o in self.book]), \
             patch.object(ExpiryEngine, "_fetch_future_positions", lambda _s: list(self.futures)), \
             patch.object(ExpiryEngine, "_fetch_underlying_ltps", ltps), \
             patch.object(expiry, "timestamp_indian", lambda: now.astimezone(IST)), \
             patch.object(expiry, "_future_matches_option_devolvement", lambda o, f: True), \
             patch("backend.api.algo.derivatives._load_instruments_items", AsyncMock()), \
             patch("backend.api.algo.expiry_stale_hold.reconcile_held_closes", AsyncMock()), \
             patch("backend.shared.helpers.alert_utils._DISPATCH_LOGGER", self.dispatch):
            await trig.expiry_cycle_trigger_once(
                now, is_prod=lambda: True, close_resolver=lambda e, d: CLOSE,
                load_state=AsyncMock(return_value=state), make_engine=make_engine,
                run=self.run, alert=AsyncMock(), supersede=AsyncMock())

    def alerts(self):
        return [c.kwargs["extra"] for c in self.dispatch.critical.call_args_list]


@pytest.fixture(autouse=True)
def _clean():
    expiry_escalation.reset_episodes()
    trig.reset_trigger()
    yield
    expiry_escalation.reset_episodes()
    trig.reset_trigger()


@pytest.mark.asyncio
async def test_netted_at_t25_crossing_at_t2_warns_at_t25():
    replay = _Replay(_book())
    await replay.at(25, 124300.0)
    assert replay.run.await_count == 0                      # netted: nothing staged
    alerts = replay.alerts()
    assert len(alerts) == 1
    body = alerts[0]["body"]
    assert alerts[0]["action_required"] is True
    assert "above 124375.50" in body and f"BUY 100 {CALL}" in body and f"BUY 100 {PUT}" in body
    assert "125000PE" not in body and ACCT not in body
    assert {p.tradingsymbol: (p.residual_qty, p.needs_close)
            for p in replay.engine.state.positions} == {
        CALL: (0, False), PUT: (0, False), "GOLD26DEC125000PE": (0, False)}

    await replay.at(24, 124310.0)                           # same leg set: once a day
    assert len(replay.alerts()) == 1

    await replay.at(2, 124440.0)
    assert replay.run.await_count == 1
    staged = replay.run.await_args.args[2]
    assert {p.tradingsymbol: p.residual_qty for p in staged} == {CALL: -100, PUT: -100}
    assert len(replay.alerts()) == 1                        # the warning came at T-25 only


@pytest.mark.asyncio
async def test_far_from_any_strike_sends_nothing():
    replay = _Replay([_opt(110000, "CE", -100), _opt(140000, "PE", -100)])
    await replay.at(25, 124000.0)
    assert replay.run.await_count == 0 and replay.alerts() == []


@pytest.mark.asyncio
async def test_margin_zero_turns_the_warning_off():
    replay = _Replay(_book(), **{"expiry.netting_break_margin_pct": 0.0})
    await replay.at(25, 124300.0)
    assert replay.alerts() == []


@pytest.mark.asyncio
async def test_a_narrower_margin_does_not_reach_the_boundary():
    replay = _Replay(_book(), **{"expiry.netting_break_margin_pct": 0.05})
    await replay.at(25, 124300.0)                           # boundary is 0.061% away
    assert replay.alerts() == []


@pytest.mark.asyncio
@pytest.mark.parametrize("minutes", [40, 2])
async def test_no_warning_before_cycle_2_or_when_no_chase_fits(minutes):
    replay = _Replay(_book())
    await replay.at(minutes, 124300.0)
    assert replay.alerts() == []


@pytest.mark.asyncio
async def test_a_future_offset_leg_is_watched_on_the_way_down():
    """Short CE offset by a long future: a fall takes the call near the money,
    which never nets against a future."""
    future = FuturePosition(account=ACCT, tradingsymbol="GOLD27FEBFUT", underlying="GOLD",
                            quantity=100, product="NRML")
    replay = _Replay([_opt(123000, "CE", -100)], futures=[future])
    await replay.at(25, 123400.0)
    body = replay.alerts()[0]["body"]
    assert "below 123123.00" in body and f"BUY 100 {CALL}" in body


@pytest.mark.asyncio
async def test_a_lone_leg_near_its_strike_is_not_a_netting_break():
    replay = _Replay([_opt(124500, "PE", -100)])
    await replay.at(25, 124800.0)
    assert replay.alerts() == []


@pytest.mark.asyncio
async def test_a_second_account_coming_into_range_does_not_repeat_the_first():
    far = [_opt(123000, "CE", -50), _opt(126000, "PE", -25), _opt(124900, "PE", -25)]
    for leg in far:
        leg.account = "ZJ0000"
    replay = _Replay(_book() + far)
    await replay.at(25, 123800.0)       # A 0.46% from 124375.5; B 0.79% from 124775
    assert len(replay.alerts()) == 1
    await replay.at(24, 124300.0)       # now both are within 0.5%
    bodies = [a["body"] for a in replay.alerts()]
    assert len(bodies) == 2
    assert "124900PE" in bodies[1] and "124500PE" not in bodies[1]


@pytest.mark.asyncio
@pytest.mark.parametrize("minutes,expected", [(28, 1), (40, 0)])
async def test_warning_starts_with_the_cycle_2_alert_lead(minutes, expected):
    from backend.api.algo import expiry_netting_watch as nw
    replay = _Replay(_book())
    with patch.object(nw, "agent_cycle", lambda n, e=None: SimpleNamespace(alert_lead=5.0)):
        await replay.at(minutes, 124300.0)
    assert len(replay.alerts()) == expected


def test_one_contract_under_two_products_keeps_both_rows():
    from backend.api.algo import expiry_netting_watch as nw
    with _bands():
        engine = ExpiryEngine()
        legs = _book() + [_opt(124500, "PE", -100)]
        legs[-1].product = "MIS"
        legs[0].quantity = -300
        for leg in legs:
            leg.underlying_ltp = 124300.0
        found = nw.find_breaks(engine, legs, [], 0.5)
    up = next(b for b in found if b["word"] == "above")
    assert sum(q for leg, q in up["legs"] if leg.tradingsymbol == PUT) == 200


def test_margin_setting_is_seeded_with_the_in_code_default():
    from backend.api.algo import expiry_netting_watch as nw
    from backend.shared.helpers.expiry_seeds import EXPIRY_SEEDS
    row = {s[1]: s for s in EXPIRY_SEEDS}[nw.SETTING]
    assert row[2] == "float" and row[3] == nw.DEFAULT_MARGIN_PCT == 0.5
    assert row[6]["min"] == 0.0 and row[6]["max"] == nw.MAX_MARGIN_PCT


# ---- the urgent message states the real minutes -----------------------------

def _row():
    return SimpleNamespace(id=None, account=ACCT, symbol=CALL, exchange="MCX",
                           transaction_type="BUY", created_at=CLOSE - timedelta(minutes=20),
                           quantity=100, filled_quantity=0, status="NO CLOSE ORDER", detail="")


@pytest.mark.parametrize("seconds,expected", [
    (600, "10 min to close"), (125, "2 min to close"), (40, "under 1 min to close"),
])
def test_urgent_title_states_the_actual_minutes(seconds, expected):
    title, _ = tc.render_legs([_row()], "urgent", "MCX", CLOSE,
                              now_utc=CLOSE - timedelta(seconds=seconds))
    assert expected in title


@pytest.mark.asyncio
async def test_urgent_check_passes_the_time_of_the_pass():
    expiry_escalation.reset_episodes()
    dispatch = MagicMock()

    async def _fetch(_now):
        return [_row()]

    with patch("backend.shared.helpers.alert_utils._DISPATCH_LOGGER", dispatch):
        await tc.expiry_terminal_check_once(CLOSE - timedelta(minutes=2), fetch_rows=_fetch,
                                            close_resolver=lambda e, d: CLOSE)
    titles = [c.kwargs["extra"]["title"] for c in dispatch.critical.call_args_list]
    assert titles and all("2 min to close" in t for t in titles)
