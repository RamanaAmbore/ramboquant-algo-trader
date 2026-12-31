"""#173 follow-up: when the listed expiry is unknown, a row open at the broker
stays visible. The date parsed from the symbol is only a guess."""
from datetime import date, datetime
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch
from zoneinfo import ZoneInfo

import pandas as pd
import pytest

from backend.api.algo import expiry_freeze

IST = ZoneInfo("Asia/Kolkata")
OPT = "GOLD26DEC123000CE"   # guessed 25 Dec, listed 31 Dec
FUT = "COPPER26OCTFUT"      # guessed 29 Oct, listed 30 Oct
CDS = "USDINR27FEBFUT"      # guessed 23 Feb, listed 24 Feb


def _row(s, e, t, x):
    return SimpleNamespace(s=s, e=e, t=t, x=x)


@pytest.fixture(autouse=True)
def _calendar():
    """Weekends only, no holidays, no special sessions."""
    with patch("backend.api.persistence.holidays_store.get_or_fetch_holidays",
               new=AsyncMock(return_value=set())), \
         patch.object(expiry_freeze, "_has_special_session", new=AsyncMock(return_value=False)):
        yield


@pytest.fixture
def contract_list():
    """A cold instruments cache; `download` is what loading it yields
    (None: the download fails)."""
    state = SimpleNamespace(download=None, cached=None, calls=0)

    async def get_or_fetch(*_a, **_kw):
        state.calls += 1
        if state.download is None:
            raise RuntimeError("download failed")
        state.cached = SimpleNamespace(items=state.download)
        return state.cached

    with patch("backend.api.cache.get_or_fetch", new=get_or_fetch), \
         patch("backend.api.cache.peek_stale",
               side_effect=lambda k: state.cached if k == "instruments" else None):
        yield state


async def _hidden(sym, exch, now):
    return await expiry_freeze.is_live_row_past_freeze_window(sym, exch, now)


@pytest.mark.asyncio
@pytest.mark.parametrize("sym,exch,now", [
    (OPT, "MCX", datetime(2026, 12, 30, 1, 0, tzinfo=IST)),
    (FUT, "MCX", datetime(2026, 10, 30, 14, 0, tzinfo=IST)),
    (CDS, "CDS", datetime(2027, 2, 24, 10, 0, tzinfo=IST)),
])
async def test_no_contract_list_keeps_the_row(contract_list, sym, exch, now):
    assert await _hidden(sym, exch, now) is False


@pytest.mark.asyncio
@pytest.mark.parametrize("sym,now", [
    (OPT, datetime(2026, 12, 30, 1, 0, tzinfo=IST)),
    (FUT, datetime(2026, 10, 30, 14, 0, tzinfo=IST)),
])
async def test_list_without_this_exchange_is_not_a_list(contract_list, sym, now):
    """One exchange's download failed: the others say nothing about it."""
    contract_list.download = [_row("NIFTY26DECFUT", "NFO", "FUT", "2026-12-29")]
    assert await _hidden(sym, "MCX", now) is False


@pytest.mark.asyncio
async def test_purged_contract_still_drops_when_its_exchange_is_listed(contract_list):
    contract_list.download = [_row("GOLD27FEBFUT", "MCX", "FUT", "2027-02-05")]
    assert await _hidden(OPT, "MCX", datetime(2026, 12, 30, 1, 0, tzinfo=IST)) is True


@pytest.mark.asyncio
async def test_boundary_follows_the_expiry_loaded_during_the_call(contract_list):
    """1 Jan 02:00: the listed expiry (31 Dec) has passed, its next open has not."""
    contract_list.download = [_row(OPT, "MCX", "CE", "2026-12-31")]
    assert await _hidden(OPT, "MCX", datetime(2027, 1, 1, 2, 0, tzinfo=IST)) is False


@pytest.mark.asyncio
async def test_live_filter_keeps_rows_without_a_list(contract_list):
    from backend.api.routes.positions import _filter_expired_live_rows

    raw = pd.DataFrame([{"tradingsymbol": FUT, "exchange": "MCX", "quantity": 1}])
    out = await _filter_expired_live_rows(raw, datetime(2026, 10, 30, 14, 0, tzinfo=IST))
    assert list(out["tradingsymbol"]) == [FUT]


# Last capture on the guessed date, restart before the next session.
_SNAPSHOT_CASES = [
    (OPT, "MCX", datetime(2026, 12, 25, 18, 0, tzinfo=IST),
     datetime(2026, 12, 29, 8, 30, tzinfo=IST), "2026-12-31", "CE"),
    (FUT, "MCX", datetime(2026, 10, 29, 23, 45, tzinfo=IST),
     datetime(2026, 10, 30, 8, 30, tzinfo=IST), "2026-10-30", "FUT"),
]


@pytest.mark.asyncio
@pytest.mark.parametrize("loads", [False, True])
@pytest.mark.parametrize("sym,exch,captured,now,listed,kind", _SNAPSHOT_CASES)
async def test_snapshot_view_keeps_the_row(contract_list, loads, sym, exch, captured,
                                           now, listed, kind):
    from backend.api.routes.positions import _union_and_filter_expiry_frozen_rows

    if loads:
        contract_list.download = [_row(sym, exch, kind, listed)]
    row = ("AB1234", sym, exch, 1, 10.0, 11.0, 0.0, 1.0, None, captured, 10.0,
           None, None, None, None, None)
    result = MagicMock()
    result.all.return_value = []
    session = AsyncMock()
    session.__aenter__.return_value = session
    session.execute.return_value = result
    with patch("backend.api.database.async_session", return_value=session):
        out = await _union_and_filter_expiry_frozen_rows([row], now)
    assert [r[1] for r in out] == [sym]


@pytest.mark.asyncio
async def test_listed_expiry_day_capture_still_leaves_after_the_boundary(contract_list):
    contract_list.download = [_row(FUT, "MCX", "FUT", "2026-10-29")]
    status = await expiry_freeze.expiry_status(
        FUT, datetime(2026, 10, 29, 23, 45, tzinfo=IST), "MCX",
        datetime(2026, 10, 30, 8, 30, tzinfo=IST))
    assert status == "refresh_eligible"


def _book_row(sym, captured):
    return ("AB1234", sym, "MCX", 1, 10.0, 11.0, 0.0, 1.0, None, captured, 10.0, None)


async def _snapshot_view(raw_rows, candidates, now):
    from backend.api.routes.positions import _union_and_filter_expiry_frozen_rows

    result = MagicMock()
    result.all.return_value = candidates
    session = AsyncMock()
    session.__aenter__.return_value = session
    session.execute.return_value = result
    with patch("backend.api.database.async_session", return_value=session):
        return [r[1] for r in await _union_and_filter_expiry_frozen_rows(raw_rows, now)]


@pytest.mark.asyncio
async def test_failed_download_is_not_retried_for_every_row(contract_list):
    old = [_book_row(f"GOLD26OCT{k}CE", datetime(2026, 10, 30, 18, 0, tzinfo=IST))
           for k in (100000, 101000, 102000, 103000, 104000)]
    await _snapshot_view([], old, datetime(2026, 12, 30, 1, 0, tzinfo=IST))
    assert contract_list.calls == 1


@pytest.mark.asyncio
async def test_frozen_row_is_found_on_a_cold_cache(contract_list):
    """Captured on its listed expiry day (31st), not on the guessed 25th."""
    contract_list.download = [_row(OPT, "MCX", "CE", "2026-12-31"),
                              _row(FUT, "MCX", "FUT", "2027-03-31")]
    captured = datetime(2026, 12, 31, 18, 0, tzinfo=IST)
    held = _book_row("CRUDEOIL27JANFUT", captured) + (None, None, None, None)
    out = await _snapshot_view([held], [_book_row(OPT, captured)],
                               datetime(2027, 1, 1, 2, 0, tzinfo=IST))
    assert OPT in out
