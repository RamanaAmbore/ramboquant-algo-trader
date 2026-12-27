"""The `day_start` bodies run for real (only network, DB and send calls mocked), and no
file of the market cycle reads an undefined global (F821; no ruff in the venv)."""
import builtins
import dis
import importlib
import types
from pathlib import Path

import pytest

from backend.tests.market_cycle_helpers import DAY
from backend.tests.market_cycle_world import World

ROOT = Path(__file__).resolve().parents[2]
MODULES = sorted(
    [str(p.relative_to(ROOT)) for p in (ROOT / "backend/api/algo").glob("market_cycle*.py")]
    + ["backend/api/background_tasks/" + n for n in
       ("holiday_calendar.py", "market_cycle_task.py", "data_refresh.py", "market_content.py",
        "session_cycle.py", "market_startup_catchup.py")]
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
    with World(nse_ok=nse_ok) as w:
        outcomes = await hc.calendar_refresh_pass(DAY)
        exchanges = hc._exchanges_to_refresh()
    assert set(outcomes) == set(exchanges)
    assert all(ok is nse_ok for ok, _ in outcomes.values())
    assert w.upserts == (exchanges if nse_ok else [])
    assert w.mirrored == (exchanges if nse_ok else [])
    assert (w.markers.get(hc._MARKER_KEY) == DAY.isoformat()) is nse_ok
