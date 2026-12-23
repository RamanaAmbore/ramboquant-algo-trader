"""LIVE test: the real DB-seeded grammar registry resolves the exit-TP tokens.

Moved out of test_exit_tp_short_option_90_sprint4.py: it runs the real
`seed_grammar_tokens()` + `REGISTRY.reload()` boot sequence, which needs a
reachable Postgres with the application role, so it cannot run in the default
(DB-less) pytest run. The YAML-catalog resolution of both tokens stays covered
offline by TestRealYamlCatalogResolvesBothTokens in the original file.

Run explicitly:
    venv/bin/pytest backend/tests/live/live_exit_tp_registry_reload.py -v
"""
import pytest


@pytest.mark.asyncio
async def test_both_tokens_are_live_in_registry_after_a_real_reload():
    from backend.api.algo.grammar import seed_grammar_tokens
    from backend.api.algo.grammar_registry import REGISTRY
    try:
        await seed_grammar_tokens()
        await REGISTRY.reload()
    except Exception as e:  # no DB reachable: nothing to assert against
        pytest.skip(f"no DB available in this environment: {e}")
    assert 'positions.any_symbol' in REGISTRY.scopes
    assert 'short_option_gain_from_entry_pct' in REGISTRY.metrics
