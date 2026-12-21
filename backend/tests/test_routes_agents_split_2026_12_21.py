"""Facade/identity guard for the agents.py split (2026-12-21)."""
import importlib
import subprocess
import sys

import pytest

import backend.api.routes.agents as facade

MOVED = {
 "agents_schemas": [
  "AgentCreateRequest",
  "AgentEventInfo",
  "AgentInfo",
  "AgentUpdateRequest",
  "InterpretRequest",
  "InterpretResponse",
  "RendererInfo",
  "_LIFESPAN_TYPES",
  "_parse_iso_dt"
 ],
 "agents_validation": [
  "_AI_PROMPT_PREFIX",
  "_AI_WHY_PREFIX",
  "_VALID_KINDS_INPUT",
  "_VALID_TRADE_MODES",
  "_age_apply_kv_to_conditions",
  "_age_build_ai_agent_row",
  "_age_coerce_val",
  "_age_given_names",
  "_age_normalize_kind",
  "_age_reject_stray_notify_key",
  "_age_resolve_trade_mode",
  "_age_validate_action_entries",
  "_age_validate_event_spec",
  "_age_validate_preamble_entries",
  "_age_validate_template_shape",
  "_age_validate_threshold_conditions",
  "_compose_ai_description",
  "_normalize_fire_at"
 ],
 "agents_dry_run": [
  "_build_dry_run_response",
  "_check_debounce_gate",
  "_check_dry_run_gates",
  "_dry_run_bound_label_values",
  "_dry_run_context",
  "_flatten_dry_run_matches"
 ],
 "agents_info": [
  "_age_is_builtin_agent",
  "_age_lifespan_expires_at_iso",
  "_agent_to_info",
  "_event_agent_resolved_channels",
  "_is_builtin_seeded_event_agent"
 ],
 "agents_ai_refine": [
  "_AI_REFINE_ACTION_INTENT_KEYWORDS",
  "_AI_REFINE_CHANNEL_INTENT_KEYWORDS",
  "_AI_REFINE_SUPPRESSED_WARNING_PREFIX",
  "_AI_REFINE_TRADE_MODE_INTENT_PATTERNS",
  "_AI_REFINE_WRITABLE_FIELDS",
  "_ai_refine_actions_safe_to_write",
  "_ai_refine_filtered_warnings",
  "_ai_refine_is_tree_driven",
  "_ai_refine_lifespan_safe_to_write",
  "_ai_refine_mentions_action_intent",
  "_ai_refine_mentions_channel_intent",
  "_ai_refine_mentions_trade_mode_intent",
  "_ai_refine_prompt_context",
  "_ai_refine_writable_fields"
 ]
}


def _cases():
    return [(m, n) for m, ns in MOVED.items() for n in ns]


@pytest.mark.parametrize("mod,name", _cases())
def test_facade_reexports_same_object(mod, name):
    new = importlib.import_module(f"backend.api.routes.{mod}")
    assert getattr(facade, name) is getattr(new, name)


@pytest.mark.parametrize("mod", sorted(MOVED))
def test_new_module_does_not_import_agents(mod):
    code = (
        f"import sys, backend.api.routes.{mod}; "
        "assert 'backend.api.routes.agents' not in sys.modules"
    )
    r = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True)
    assert r.returncode == 0, r.stderr
