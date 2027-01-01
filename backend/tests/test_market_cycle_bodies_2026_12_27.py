"""The `0530-all-start` bodies run for real (only network, DB and send calls mocked), and no
file of the market cycle reads an undefined global (F821; no ruff in the venv)."""
import builtins
import dis
import importlib
import types
from pathlib import Path

import pytest
from unittest.mock import AsyncMock, MagicMock, patch

from backend.tests.market_cycle_helpers import DAY, when
from backend.tests.market_cycle_world import World

ROOT = Path(__file__).resolve().parents[2]
MODULES = sorted(
    [str(p.relative_to(ROOT)) for p in (ROOT / "backend/api/algo").glob("market_cycle*.py")]
    + ["backend/api/background_tasks/" + n for n in
       ("holiday_calendar.py", "market_cycle_task.py", "data_refresh.py", "market_content.py",
        "session_cycle.py", "claude_market.py")]
    + ["backend/api/routes/market_cycle.py", "backend/api/database.py",
       "backend/api/database_migrations_market_cycle.py", "backend/api/models_market_cycle.py",
       "backend/api/background.py", "backend/api/app.py", "backend/shared/helpers/settings.py"])


def _codes(code):
    yield code
    for c in code.co_consts:
        if isinstance(c, types.CodeType):
            yield from _codes(c)


@pytest.mark.parametrize("path", [m for m in MODULES if (ROOT / m).exists()])
def test_no_undefined_globals(path):
    mod = importlib.import_module(path[:-3].replace("/", "."))
    code = compile((ROOT / path).read_text(), path, "exec")
    local = {i.argval for i in dis.get_instructions(code)
             if i.opname in ("STORE_NAME", "STORE_GLOBAL")}
    bad = {(i.argval, c.co_name) for c in _codes(code) for i in dis.get_instructions(c)
           if i.opname in ("LOAD_GLOBAL", "LOAD_NAME")
           and i.argval not in mod.__dict__ and i.argval not in local
           and not hasattr(builtins, i.argval)}
    assert not bad


@pytest.mark.asyncio
@pytest.mark.parametrize("nse_ok", [True, False])
async def test_calendar_refresh_body_runs_for_real(nse_ok):
    from backend.api.background_tasks import holiday_calendar as hc
    with World(nse_ok=nse_ok) as w, patch.object(hc, "timestamp_indian", return_value=when(8)):
        outcomes = await hc.calendar_refresh_pass(DAY)
        exchanges = hc._exchanges_to_refresh()
    assert set(outcomes) == set(exchanges)
    assert all(ok is nse_ok for ok, _ in outcomes.values())
    assert sorted(w.upserts) == (sorted(exchanges) if nse_ok else [])     # legacy: set order
    assert sorted(w.mirrored) == (sorted(exchanges) if nse_ok else [])
    assert (w.markers.get(hc._MARKER_KEY) == DAY.isoformat()) is nse_ok


@pytest.mark.asyncio
async def test_calendar_retry_refetches_only_pending_and_runs_the_rest_once():
    from backend.api.background_tasks import holiday_calendar as hc
    calls, fail = [], {"MCX"}

    async def once(exch):
        calls.append(exch)
        return exch not in fail, 1

    warm, prime, mark, tokens = AsyncMock(), AsyncMock(), AsyncMock(), MagicMock()
    now = [when(5, 30)]
    with patch.object(hc, "_refresh_once", once), \
         patch.object(hc, "timestamp_indian", lambda: now[0]), \
         patch.object(hc.exchange_clock, "load_today_open_time", AsyncMock()) as load, \
         patch("backend.brokers.broker_apis.warm_special_sessions_cache", warm), \
         patch.object(hc, "_resolve_market_status_today", prime), \
         patch.object(hc, "_hr_mark_done", mark), \
         patch.object(hc, "_refresh_tokens", tokens), \
         patch.object(hc, "_RUN", {}):
        with pytest.raises(RuntimeError):
            await hc.calendar_refresh_pass(DAY)
        warm.assert_not_awaited()
        prime.assert_not_awaited()
        tokens.assert_not_called()
        fail.clear()
        now[0] = when(6)
        await hc.calendar_refresh_pass(DAY)
    assert sorted(calls) == ["CDS", "MCX", "MCX", "NSE"]     # #145: currency feed too
    for once_only in (load, warm, prime, mark):
        once_only.assert_awaited_once()
    tokens.assert_called_once()


@pytest.mark.asyncio
@pytest.mark.parametrize("bad", ["NSE", "MCX"])     # set order varies: try both
async def test_calendar_crash_after_one_exchange_never_marks_the_day_done(bad):
    from backend.api.background_tasks import holiday_calendar as hc

    async def once(exch):
        if exch == bad:
            raise RuntimeError("boom")
        return True, 1

    mark = AsyncMock()
    with patch.object(hc, "_refresh_once", once), \
         patch.object(hc.exchange_clock, "load_today_open_time", AsyncMock()), \
         patch("backend.brokers.broker_apis.warm_special_sessions_cache", AsyncMock()), \
         patch.object(hc, "_resolve_market_status_today", AsyncMock()), \
         patch.object(hc, "_hr_mark_done", mark), \
         patch.object(hc, "_refresh_tokens", MagicMock()), \
         patch.object(hc, "_RUN", {}):
        assert await hc.calendar_refresh_pass(DAY) == {}
    mark.assert_not_awaited()
