"""#90 (CFG-05): seeded settings / YAML keys with no reader are retired.

Pins that the dead keys are gone and that every remaining seed in the
formerly-affected families still has a reader somewhere.
"""
from pathlib import Path

import yaml

from backend.shared.helpers.settings import SEEDS, EXTRA_SEEDS, PERF_SEEDS, CLAUDE_MARKET_SEEDS

ROOT = Path(__file__).resolve().parents[2]
RETIRED = {
    "templates.wing_min_oi", "templates.wing_chain_radius",
    "templates.trail_poll_interval_seconds", "templates.oco_pair_poll_seconds",
    "templates.tp_limit_tick_offset_nfo", "templates.tp_limit_tick_offset_default",
    "templates.wing_min_oi_hard_reject", "notifications.notify_on_deploy",
    "notifications.ntfy_enabled", "polling.fast_ms",
}


def _all_keys():
    return {t[1] for grp in (SEEDS, EXTRA_SEEDS, PERF_SEEDS, CLAUDE_MARKET_SEEDS) for t in grp}


def test_retired_keys_not_seeded():
    assert not (RETIRED & _all_keys())


def test_live_neighbours_still_seeded():
    keys = _all_keys()
    for k in ("templates.wing_max_spread_pct", "pulse.tick_interval_ms",
              "ui.ltp_flash_pct", "polling.slow_ms", "notifications.telegram_enabled"):
        assert k in keys


def test_templates_wing_max_spread_has_reader():
    src = (ROOT / "backend/api/algo/spread_check.py").read_text()
    assert "templates.wing_max_spread_pct" in src


def test_yaml_dead_blocks_removed():
    cfg = yaml.safe_load((ROOT / "backend/config/backend_config.yaml").read_text())
    assert "orders" not in cfg and "template" not in cfg


def test_no_backend_reader_of_retired_keys():
    import subprocess
    for k in RETIRED:
        out = subprocess.run(["grep", "-rlF", f'"{k}"', str(ROOT / "backend/api"), str(ROOT / "backend/shared")],
                             capture_output=True, text=True).stdout.split()
        out = [o for o in out if "/tests/" not in o and o.endswith(".py")]
        assert not out, (k, out)
