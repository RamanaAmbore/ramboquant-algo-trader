"""Drift check for frontend/src/lib/generated/platformFacts.json.

`scripts/generate_platform_facts.py` derives the About page's counts (MCP
tools, broker adapters, execution modes, chart libraries) from the real
sources by AST/JSON parse. This fails whenever the committed JSON is stale
relative to those sources, mirroring test_exchange_artifacts_drift.py.
"""

from __future__ import annotations

import json

from scripts.generate_platform_facts import (
    OUTPUT_PATH,
    broker_adapters,
    build_facts,
    execution_modes,
    mcp_tool_breakdown,
    render_platform_facts_json,
)

_REGEN = "`venv/bin/python -m scripts.generate_platform_facts`"


def test_committed_platform_facts_match_the_registries():
    assert OUTPUT_PATH.exists(), f"{OUTPUT_PATH} is missing - run {_REGEN}"
    assert OUTPUT_PATH.read_text() == render_platform_facts_json(), (
        f"platformFacts.json is stale relative to the MCP server / broker registry / "
        f"execution modes - regenerate with {_REGEN}"
    )


def test_mcp_split_is_exhaustive_and_persist_list_is_pinned():
    m = mcp_tool_breakdown()
    assert m["read"] + m["persist"] + m["gated"] == m["total"]
    # A new save_* tool must be a conscious decision (drafts must land inactive).
    assert m["persistTools"] == ["save_agent_draft", "save_research_thread"]
    # Every gated write takes a per-call confirm token (the only gate marker).
    assert m["gated"] == len(m["gatedTools"]) >= 6


def test_adapters_are_distinct_classes_not_alias_keys():
    # `kite` (legacy) and `zerodha_kite` both map to KiteBroker.
    assert broker_adapters() == ["DhanBroker", "GrowwBroker", "KiteBroker"]


def test_execution_modes_exclude_idle_and_halt():
    modes = execution_modes()
    assert "idle" not in modes and "halt" not in modes
    assert {"live", "paper", "shadow", "sim", "replay"} <= set(modes)


def test_json_is_valid_and_has_no_chart_library():
    facts = json.loads(OUTPUT_PATH.read_text())
    assert facts == build_facts()
    assert facts["chartLibraries"]["count"] == 0
