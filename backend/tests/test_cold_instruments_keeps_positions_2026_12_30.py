"""Right after a restart the instruments list is cold and the symbol-parsed
expiry is only a guess (December gold: 25th guessed, 31st listed). A live
option must not be hidden on that guess."""
from datetime import date, datetime
from zoneinfo import ZoneInfo

import pytest

from backend.api.algo import expiry_freeze, grammar, instruments_warm

NOW = datetime(2026, 12, 30, 1, 0, tzinfo=ZoneInfo("Asia/Kolkata"))
SYM = "GOLD26DEC123000CE"


def _setup(monkeypatch, *, loads: bool):
    state = {"warm": False}

    async def warm(_rows, wait_seconds=0):
        state["warm"] = loads

    monkeypatch.setattr(instruments_warm, "warm_instruments_on_miss", warm)
    monkeypatch.setattr(instruments_warm, "_is_warm", lambda: state["warm"])
    monkeypatch.setattr(grammar, "_real_expiry_date_for_symbol",
                        lambda _s: date(2026, 12, 31) if state["warm"] else None)


@pytest.mark.asyncio
async def test_list_loads_and_live_option_is_kept(monkeypatch):
    _setup(monkeypatch, loads=True)
    assert await expiry_freeze.is_live_row_past_freeze_window(SYM, "MCX", NOW) is False


@pytest.mark.asyncio
async def test_no_list_never_hides_a_row_on_a_guess(monkeypatch):
    _setup(monkeypatch, loads=False)
    assert await expiry_freeze.is_live_row_past_freeze_window(SYM, "MCX", NOW) is False
