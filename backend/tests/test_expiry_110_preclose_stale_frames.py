"""#110: the expiry pre-close alert runs the same stale-frame check the close
path runs (`expiry_frame_flags`), on the frames its own scan read.

Both pre-close renderers go through `_v2_expiry_scan_and_render`: the section
of the per-exchange alert and the single close agent's cycle alert (`_render`).
"""
from types import SimpleNamespace
from unittest.mock import patch

import pytest

from backend.api.algo import chase as _chase  # noqa: F401  (import order)
from backend.api.algo import agent_engine_rich_alert as ra
from backend.api.algo import expiry_close_cycle_action as action
from backend.api.algo import expiry_escalation, expiry_frame_flags as ff


@pytest.fixture(autouse=True)
def _fresh():
    expiry_escalation.reset_episodes()
    yield
    expiry_escalation.reset_episodes()


@pytest.fixture
def records():
    out = []
    with patch("backend.shared.helpers.alert_utils._DISPATCH_LOGGER") as lg:
        lg.critical.side_effect = lambda msg, extra=None: out.append(extra)
        yield out


def _engine(**flags):
    class _Engine:
        def __init__(self, *a, **k):
            self.state = SimpleNamespace(positions=[])
            self._position_frames = [SimpleNamespace(attrs={"account": "ZG0790", **flags})]

        def scan_positions(self):
            return []

    return patch("backend.api.algo.expiry.ExpiryEngine", _Engine)


def _titles(records):
    return [r["title"] for r in records]


STALE_TITLE = "Expiry scan on stale position data: check by hand"


@pytest.mark.parametrize("flag", ff.FLAGS)
@pytest.mark.asyncio
async def test_preclose_section_alerts_on_a_flagged_frame_even_when_empty(flag, records):
    with _engine(**{flag: True}):
        assert await ra._v2_expiry_preclose_alert_section({}, "MCX") is None
    assert _titles(records) == [STALE_TITLE]
    assert "ZG0790" not in records[0]["body"] and flag in records[0]["body"]


@pytest.mark.asyncio
async def test_cycle_alert_render_runs_the_check(records):
    with _engine(stale=True):
        await action._render("MCX")
    assert _titles(records) == [STALE_TITLE]


@pytest.mark.asyncio
async def test_fresh_frames_are_quiet(records):
    with _engine():
        await ra._v2_expiry_preclose_alert_section({}, "MCX")
    assert records == []


@pytest.mark.asyncio
async def test_morning_preview_is_unchanged(records):
    with _engine(stale=True):
        await ra._v2_expiry_morning_preview({}, "MCX")
    assert records == []


@pytest.mark.asyncio
async def test_an_early_preclose_alert_does_not_silence_the_close_paths_alert(records):
    with _engine(stale=True) as engine:
        await ra._v2_expiry_preclose_alert_section({}, "MCX")
        ff.report_degraded_position_frames(None, engine(), SimpleNamespace(now=None), {"MCX"})
    assert _titles(records) == [STALE_TITLE, STALE_TITLE]
