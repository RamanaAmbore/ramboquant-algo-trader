"""Expiry close-cycle settings are seeded, so the boot prune keeps an
operator's edit (#111, #112, #114, #116). Defaults equal the in-code ones."""
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from backend.api.algo import chase as _chase  # noqa: F401  (import order: chase first)
from backend.api.algo import chase_close_pricing as ccp
from backend.api.algo.expiry_cycle_offsets import OFFSETS
from backend.api.algo.expiry_hold_policy import DEFAULT_HOLD_MINUTES
from backend.shared.helpers import settings as st
from backend.shared.helpers.expiry_seeds import EXPIRY_SEEDS

KEYS = {
    "expiry.close_marketable_attempts", "expiry.close_max_through_pct",
    "expiry.close_one_sided_max_pct", "expiry.close_hold_minutes",
    "expiry.urgent_alert_before_close_min", "expiry.post_close_report_after_min",
    "expiry.readiness_check_after_open_min",
}
BY_KEY = {s[1]: s for s in EXPIRY_SEEDS}


def test_required_keys_are_in_the_boot_seed_list():
    seeded = {s[1] for s in st.SEEDS}
    assert KEYS <= seeded
    assert set(OFFSETS) <= seeded, "every offset in expiry_cycle_offsets must be seeded"


def test_seed_keys_are_unique_and_well_formed():
    all_keys = [s[1] for s in st.SEEDS]
    for key in BY_KEY:
        assert all_keys.count(key) == 1
    for cat, key, vtype, default, desc, _units, _schema in EXPIRY_SEEDS:
        assert cat == "expiry" and key.startswith("expiry.") and desc
        assert vtype in ("int", "float", "string") and isinstance(default, (int, float, str))


def test_seed_defaults_match_the_in_code_defaults():
    assert BY_KEY["expiry.close_marketable_attempts"][3] == ccp._FINAL_ATTEMPTS
    assert BY_KEY["expiry.close_max_through_pct"][3] == ccp._MAX_THROUGH_PCT
    assert BY_KEY["expiry.close_one_sided_max_pct"][3] == ccp._ONE_SIDED_MAX_PCT
    assert BY_KEY["expiry.close_hold_minutes"][3] == DEFAULT_HOLD_MINUTES
    for key, (default, lo, hi) in OFFSETS.items():
        assert BY_KEY[key][3] == default
        assert BY_KEY[key][6]["min"] == lo and BY_KEY[key][6]["max"] == hi


@pytest.mark.asyncio
async def test_boot_prune_keeps_operator_rows_for_these_keys():
    existing = {k: SimpleNamespace(key=k) for k in KEYS | {"expiry.no_such_retired_key"}}
    session = SimpleNamespace(execute=AsyncMock())
    removed = await st._prune_retired_keys(session, existing, {s[1] for s in st.SEEDS})
    assert removed == 1                      # only the unknown key goes
    stmt = str(session.execute.call_args[0][0].compile(compile_kwargs={"literal_binds": True}))
    assert "expiry.no_such_retired_key" in stmt
    for k in KEYS:
        assert k not in stmt


@pytest.mark.asyncio
async def test_characterise_unseeded_key_would_be_pruned():
    existing = {k: SimpleNamespace(key=k) for k in KEYS}
    session = SimpleNamespace(execute=AsyncMock())
    seeds_without = {s[1] for s in st.SEEDS} - KEYS
    assert await st._prune_retired_keys(session, existing, seeds_without) == len(KEYS)
