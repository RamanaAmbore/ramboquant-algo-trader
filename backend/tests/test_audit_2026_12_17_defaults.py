"""Audit 2026-12-17 P3: default-consistency checks."""
from __future__ import annotations

import inspect
import re


def test_sim_notify_during_run_default_agrees_with_seed():
    from backend.shared.helpers.settings import SEEDS
    seed = next(r for r in SEEDS if r[1] == "simulator.notify_during_run")
    import backend.api.routes.simulator as sim
    import backend.api.algo.event_agents as ea
    for src in (inspect.getsource(sim), inspect.getsource(ea)):
        m = re.search(r'get_bool\("simulator\.notify_during_run",\s*(True|False)\)', src)
        assert m and (m.group(1) == "True") is seed[3]
