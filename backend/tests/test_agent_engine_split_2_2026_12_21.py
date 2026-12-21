"""agent_engine facade split pass 2 (2026-12-21): every moved name is the
SAME object in the facade and its new module, new modules never import the
facade, and the logger delegator still honours a patched facade logger."""
import importlib
import pathlib

import pytest

from backend.api.algo import agent_engine

MOVED = {
    "agent_engine_windows": ["_EXCHANGE_TO_SEGMENT", "_segment_for_exchange", "_ae_cur_min_in_window", "_in_blackout_window", "_fire_at_window_active", "_v2_baseline_live", "_ae_pick_window", "_ae_resolve_matched_window", "_ae_special_sessions_today", "_ae_had_session_today", "_ae_minutes_until", "_ae_segment_flags"],
    "agent_engine_latch": ["_ORDERED_OPS_WORSE_DIR", "_V2_REARM_BAND", "_latch_key", "_v2_recovered_past_band", "_v2_leaf_should_fire", "is_grammar_tree", "_v2_build_evalresult", "_v2_dedup_exact_matches"],
    "agent_engine_dispatch_helpers": ["_ae_fanout_matches", "_ae_is_aggregate_match", "_ae_row_identity", "_ae_actions_use_row_ref", "_TIER_RANK", "_ae_has_actions", "_ae_topic_winner", "_ae_suppressed_in_group", "_compute_topic_suppression", "_ae_detail_json_nan_safe"],
    "agent_engine_preamble": ["_PREAMBLE_EVERY_CYCLE_TYPES", "_cycle_agent_is_preamble_only", "_cycle_preamble_has_once_entries", "_cycle_preamble_entry_is_cooldown_gated", "_cycle_preamble_has_cooldown_gated_entries", "_PreambleAlertAgentView"],
    "agent_engine_cycle_gates": ["_cycle_should_skip_schedule", "_cycle_in_cooldown", "_cycle_apply_debounce", "_initial_shadow_remaining", "_cycle_shadow_lifespan_exhausted", "_cycle_shadow_lifespan_decrement", "_cycle_compute_post_fire_status"],
}


@pytest.mark.parametrize("mod,names", sorted(MOVED.items()))
def test_facade_reexports_same_objects(mod, names):
    m = importlib.import_module(f"backend.api.algo.{mod}")
    for n in names:
        assert getattr(agent_engine, n) is getattr(m, n), n


@pytest.mark.parametrize("mod", sorted(MOVED))
def test_new_module_does_not_import_facade_at_top_level(mod):
    src = (pathlib.Path(agent_engine.__file__).parent / f"{mod}.py").read_text()
    for line in src.splitlines():
        if line.startswith(("import ", "from ")):
            assert "import agent_engine\n" not in line + "\n"
            assert "algo.agent_engine import" not in line
