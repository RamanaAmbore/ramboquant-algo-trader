"""#41 CFG-35: USD/INR in the macro block comes from the live FX table, not a
hand-kept value."""
from unittest.mock import AsyncMock, patch

import pytest

from backend.api.routes import economic
from backend.shared.helpers import fx_macros, fx_rates
from backend.shared.helpers.utils import config

LIVE = {"rates": {"USD": 0.0125}, "as_of": "2027-01-01", "stale": False}
OLD = {"repo_rate_pct": 1.0, "inr_usd": 1.0, "inr_usd_as_of": "2000-01-01"}


def test_the_yaml_keeps_no_rate():
    assert not {"inr_usd", "inr_usd_as_of"} & set(config.get("macros") or {})


@pytest.mark.asyncio
async def test_live_rate_replaces_any_configured_one():
    with patch.object(fx_rates, "get_fx_rates", AsyncMock(return_value=LIVE)):
        out = await fx_macros.with_live_usd_inr(OLD)
    assert out == {"repo_rate_pct": 1.0, "inr_usd": 80.0, "inr_usd_as_of": "2027-01-01"}


@pytest.mark.asyncio
@pytest.mark.parametrize("reply", [{"return_value": {"rates": None}}, {"side_effect": OSError("down")}])
async def test_no_rate_means_no_figure_rather_than_an_old_one(reply):
    with patch.object(fx_rates, "get_fx_rates", AsyncMock(**reply)):
        out = await fx_macros.with_live_usd_inr(OLD)
    assert out == {"repo_rate_pct": 1.0}


@pytest.mark.asyncio
async def test_economic_snapshot_serves_the_live_rate():
    with patch.object(fx_rates, "get_fx_rates", AsyncMock(return_value=LIVE)):
        snap = await economic.EconomicController.snapshot.fn(None)
    assert (snap.inr_usd.value, snap.inr_usd.as_of) == (80.0, "2027-01-01")
