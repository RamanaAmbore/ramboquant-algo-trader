"""#102: the primary Gemini model name has one accessor (genai_helpers.primary_model)."""
from pathlib import Path

from backend.shared.helpers import genai_helpers
from backend.shared.helpers.utils import ramboq_config

ROOT = Path(__file__).resolve().parents[1]


def test_primary_model_reads_yaml_then_default(monkeypatch):
    monkeypatch.setitem(ramboq_config, "genai_model", "x-model")
    assert genai_helpers.primary_model() == "x-model"
    assert genai_helpers._model() == "x-model"
    monkeypatch.delitem(ramboq_config, "genai_model")
    assert genai_helpers.primary_model() == genai_helpers.DEFAULT_PRIMARY_MODEL == "gemini-3.5-flash"


def test_no_other_literal_primary_default():
    for rel in ("shared/helpers/genai_api.py", "api/algo/agent_ai.py"):
        assert "'genai_model'" not in (ROOT / rel).read_text()
        assert '"genai_model"' not in (ROOT / rel).read_text()


def test_explicit_cfg_wins():
    assert genai_helpers.primary_model({"genai_model": "y"}) == "y"
    assert genai_helpers.primary_model({}) == "gemini-3.5-flash"
