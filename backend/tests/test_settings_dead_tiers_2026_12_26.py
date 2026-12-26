"""#101: the legacy flat-alias YAML tier is gone; live tiers are unchanged."""
from unittest.mock import patch

from backend.shared.helpers import settings


def test_legacy_alias_function_removed():
    assert not hasattr(settings, "_legacy_alias_lookup")


def test_no_alias_key_in_real_yaml_resolves_a_seed():
    """Characterisation: every seeded key resolves from the live YAML only via
    the flat/nested shapes, never through an alert_/performance_ alias."""
    from backend.shared.helpers.utils import config
    for _, key, *_ in [(s[0], s[1]) for s in settings.SEEDS]:
        flat = key.split(".", 1)[-1]
        assert config.get("alert_" + flat) is None
        assert config.get("performance_" + flat) is None


def test_nested_lookup_live_tier_unchanged():
    cfg = {"algo": {"x": 5}, "d": {"sub": {}}}
    with patch.object(settings, "yaml_config", cfg):
        assert settings._nested_yaml_lookup("algo.x") == "5"
        assert settings._nested_yaml_lookup("algo.y") is None
        assert settings._nested_yaml_lookup("d.sub") is None
        assert settings._nested_yaml_lookup("zz.x") is None
