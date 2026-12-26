"""#110 R11: freeze-quantity slicing at staging and the T-75 margin preflight.

Characterised first: a close above the freeze quantity was staged as one
order (the exchange rejects it), and the cycle 1 alert said nothing about
whether the close could be afforded.
"""
import json
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch
from zoneinfo import ZoneInfo

import pytest

from backend.api.algo import chase as _chase  # noqa: F401  (import order)
from backend.api.algo import expiry_cycle_rules as rules, expiry_cycles as ec
from backend.api.algo import expiry_freeze_slice as fs
from backend.api.algo.expiry import OptionPosition
from backend.shared.helpers.expiry_seeds import EXPIRY_SEEDS

IST = ZoneInfo("Asia/Kolkata")
CLOSE = datetime(2026, 12, 29, 15, 30, tzinfo=IST).astimezone(timezone.utc)
SYM = "NIFTY26DEC24000CE"
AGENT = SimpleNamespace(id=7, slug="expiry-day-nse-itm-auto-close", name="x")


def _pos(residual=5400, needs_close=True, acct="ZG0790"):
    return OptionPosition(account=acct, tradingsymbol=SYM, exchange="NFO", instrument_type="CE",
                          underlying="NIFTY", strike=24000.0, expiry=CLOSE.date(), quantity=residual,
                          product="NRML", ltp=120.0, needs_close=needs_close, residual_qty=residual)


def _row(mins, status, i=1, side="SELL", filled_ago_s=None, detail=""):
    created = CLOSE - timedelta(minutes=mins)
    return SimpleNamespace(id=i, account="ZG0790", symbol=SYM, transaction_type=side, exchange="NFO",
                           created_at=created, status=status, detail=detail, broker_order_id="B1",
                           filled_at=None if filled_ago_s is None else filled_ago_s, last_attempt_at=None)


def _setting(value):
    return patch("backend.shared.helpers.settings.get_string",
                 side_effect=lambda k, d="": value if k == fs.SETTING_KEY else d)


ENGINE = SimpleNamespace(_instruments_cache={"NFO": [{"tradingsymbol": SYM, "lot_size": 75}]})


def test_characterise_without_a_freeze_quantity_nothing_is_capped():
    with _setting("{}"):
        assert [p.residual_qty for p in fs.cap_to_freeze(ENGINE, [_pos(5400)])] == [5400]


@pytest.mark.parametrize("residual,expect", [(5400, 1800), (-5400, -1800), (1800, 1800), (900, 900)])
def test_staged_quantity_is_capped_at_the_freeze_quantity(residual, expect):
    with _setting(json.dumps({"NIFTY": 1800})):
        out = fs.cap_to_freeze(ENGINE, [_pos(residual)])
    assert [p.residual_qty for p in out] == [expect] and out[0].tradingsymbol == SYM


def test_the_instrument_row_wins_over_the_setting_and_a_bad_setting_is_ignored():
    engine = SimpleNamespace(_instruments_cache={"NFO": [{"tradingsymbol": SYM, "freeze_qty": 900}]})
    with _setting(json.dumps({"NIFTY": 1800})):
        assert fs.cap_to_freeze(engine, [_pos(5400)])[0].residual_qty == 900
    with _setting("not json"):
        assert fs.cap_to_freeze(ENGINE, [_pos(5400)])[0].residual_qty == 5400


async def _fire(mins, rows, now_offset_s=0):
    engine = SimpleNamespace(close_positions=AsyncMock(), _instruments_cache=ENGINE._instruments_cache)
    now = CLOSE - timedelta(minutes=mins) + timedelta(seconds=now_offset_s)
    with _setting(json.dumps({"NIFTY": 1800})):
        await ec.run_close_cycles(AGENT, engine, [_pos(5400)], SimpleNamespace(now=now),
                                  fetch_rows=AsyncMock(return_value=list(rows)),
                                  minutes_resolvers={"NFO": lambda c, r: float(mins)},
                                  close_resolver=lambda e, d: CLOSE)
    return engine.close_positions


@pytest.mark.asyncio
async def test_first_slice_is_staged_under_the_cycle_policy():
    call = await _fire(70, [])
    assert [p.residual_qty for p in call.call_args.args[0]] == [1800]
    assert call.call_args.kwargs["release_policy"]["after_min"] == 30.0


@pytest.mark.asyncio
@pytest.mark.parametrize("mins,cycle", [(38, 1), (12, 2)])
async def test_next_slice_follows_a_filled_slice_with_zero_hold(mins, cycle):
    staged_at = 70 if cycle == 1 else 25
    call = await _fire(mins, [_row(staged_at, "FILLED")])
    assert call.await_count == 1 and [p.residual_qty for p in call.call_args.args[0]] == [1800]
    policy = call.call_args.kwargs["release_policy"]
    assert policy["after_min"] == 0.0 and policy["cycle"] == cycle


@pytest.mark.asyncio
async def test_no_next_slice_until_the_filled_row_has_settled():
    """A fill 30 s ago: the scan may still show the old position."""
    row = _row(25, "FILLED")
    row.filled_at = CLOSE - timedelta(minutes=12, seconds=30)
    assert (await _fire(12, [row])).await_count == 0
    row.filled_at = CLOSE - timedelta(minutes=12) - timedelta(seconds=rules.RESTAGE_SETTLE_SECONDS)
    assert (await _fire(12, [row])).await_count == 1


def test_settle_delay_also_guards_the_cycle_2_non_fill_restage():
    now = CLOSE - timedelta(minutes=12)
    row = _row(25, "UNFILLED")
    row.last_attempt_at = (now - timedelta(seconds=20)).timestamp()
    assert rules.restage_keys([row], 2, CLOSE, now) == set()
    row.last_attempt_at = (now - timedelta(seconds=120)).timestamp()
    assert rules.restage_keys([row], 2, CLOSE, now) == {("ZG0790", SYM, "SELL")}


def test_slices_are_bounded_and_never_follow_an_operator_action():
    many = [_row(25 - i * 0.5, "FILLED", i=i + 1) for i in range(rules.MAX_SLICES + 1)]
    assert rules.restage_keys(many, 2, CLOSE) == set()
    assert rules.restage_keys([_row(25, "FILLED", detail="x · killed by operator")], 2, CLOSE) == set()
    assert rules.restage_keys([_row(70, "UNFILLED")], 1, CLOSE) == set()       # cycle 1 non-fill: no


@pytest.mark.asyncio
async def test_preflight_lines_name_margin_and_freeze_blockers_per_leg():
    async def run(account, order):
        assert order["intent"] == "close" and order["quantity"] == 5400 and order["product"] == "NRML"
        if account == "ZJ6294":
            return {"ok": False, "blocked": [{"code": "MARGIN_SHORTFALL", "reason": "short by 1,20,000"}]}
        return {"ok": True, "blocked": []}
    text = await fs.preflight_section(
        [_pos(5400), _pos(-5400, acct="ZJ6294"), _pos(75, needs_close=False)], run=run)
    lines = text.splitlines()
    assert lines[0].startswith("Preflight") and len(lines) == 3
    assert lines[1].endswith(f"SELL 5400 {SYM}: OK")
    assert "BUY 5400" in lines[2] and "MARGIN_SHORTFALL: short by 1,20,000" in lines[2]
    assert "ZG0790" not in text and "ZJ6294" not in text


@pytest.mark.asyncio
async def test_preflight_never_raises_and_is_absent_when_nothing_closes():
    assert await fs.preflight_section([_pos(75, needs_close=False)], run=AsyncMock()) is None
    text = await fs.preflight_section([_pos(75)], run=AsyncMock(side_effect=RuntimeError("down")))
    assert "preflight could not run (down)" in text


def _ctx(mins):
    return {"position_rows": [], "segment_flags": {"nse_open": True, "minutes_until_nse_close": mins}}


@pytest.mark.asyncio
@pytest.mark.parametrize("ctx,expect", [
    (_ctx(75), "Close:\n  leg\nPreflight: OK"),     # cycle 1 alert (T-75)
    (_ctx(30), "Close:\n  leg"),                    # cycle 2 alert (T-30): no block
    ({"position_rows": []}, "Close:\n  leg"),       # no countdown: no block, no broker call
])
async def test_only_the_cycle_1_preclose_alert_carries_the_preflight(ctx, expect):
    from backend.api.algo import agent_engine_rich_alert as ra

    async def _scan(exchange):
        return "Close:\n  leg", [_pos(75)]
    section = AsyncMock(return_value="Preflight: OK")
    with patch.object(ra, "_v2_expiry_scan_and_render", _scan), \
            patch.object(fs, "preflight_section", section):
        assert await ra._v2_expiry_preclose_alert_section(ctx, "NFO") == expect
    assert section.await_count == (1 if "Preflight" in expect else 0)


def test_the_setting_is_seeded_empty():
    by_key = {row[1]: row for row in EXPIRY_SEEDS}
    assert by_key[fs.SETTING_KEY][3] == "{}"
