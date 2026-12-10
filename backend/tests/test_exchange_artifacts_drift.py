"""
Generated-artifact drift check for the canonical exchange registry.

`scripts/generate_exchange_artifacts.py` mirrors `backend/shared/
exchanges.py` into `frontend/src/lib/generated/exchanges.json` and the
`exchange` enum block inside `agent_grammar.yaml`'s `place_order`/`order`/
`close_position` action tokens. This is the "CI diff check" called for by
`.claude/PLAN.md` (implemented as a pytest test rather than a separate CI
job for this round) — it fails loud, in-memory, with no subprocess and no
write to either committed file, whenever either artifact disagrees with
what the generator would produce today.
"""

from __future__ import annotations

from scripts.generate_exchange_artifacts import (
    EXCHANGES_JSON_PATH,
    GRAMMAR_YAML_PATH,
    render_exchange_enum_block,
    render_exchanges_json,
    render_grammar_yaml,
)
from backend.shared.exchanges import ALL_EXCHANGES


class TestExchangesJsonNotStale:
    def test_committed_exchanges_json_matches_the_registry(self):
        assert EXCHANGES_JSON_PATH.exists(), (
            f"{EXCHANGES_JSON_PATH} is missing — run "
            "`venv/bin/python -m scripts.generate_exchange_artifacts`"
        )
        committed = EXCHANGES_JSON_PATH.read_text()
        expected = render_exchanges_json()
        assert committed == expected, (
            "frontend/src/lib/generated/exchanges.json is stale relative to "
            "backend/shared/exchanges.py — regenerate with "
            "`venv/bin/python -m scripts.generate_exchange_artifacts`"
        )


class TestGrammarYamlExchangeEnumNotStale:
    def test_committed_yaml_already_reflects_the_full_registry(self):
        """Regenerating from the COMMITTED file must be a complete no-op —
        i.e. the committed YAML already carries the fully-migrated block,
        not the pre-migration one."""
        committed = GRAMMAR_YAML_PATH.read_text()
        regenerated = render_grammar_yaml(committed)
        assert regenerated == committed, (
            "backend/config/grammars/agent_grammar.yaml's exchange enum is "
            "stale relative to backend/shared/exchanges.py — regenerate "
            "with `venv/bin/python -m scripts.generate_exchange_artifacts`"
        )

    def test_enum_block_appears_exactly_three_times(self):
        """Pins the exact count this generator assumes (place_order,
        order, close_position) — a 4th or 2nd copy would mean either a new
        action token needs wiring in, or one of the three was edited by
        hand and diverged."""
        committed = GRAMMAR_YAML_PATH.read_text()
        block = render_exchange_enum_block()
        assert committed.count(block) == 3

    def test_expiry_auto_close_enum_is_untouched(self):
        """The generator must never widen `expiry_auto_close`'s own
        separate, narrower `[NFO, MCX]` enum — that is ExpiryEngine's own
        two supported exchanges, not a general exchange selector."""
        committed = GRAMMAR_YAML_PATH.read_text()
        assert "      - NFO\n      - MCX\n      required: false\n      description: Optional" in committed

    def test_full_exchange_list_present_in_committed_yaml(self):
        committed = GRAMMAR_YAML_PATH.read_text()
        for code in ALL_EXCHANGES:
            assert f"      - {code}\n" in committed, f"{code} missing from the committed YAML"
