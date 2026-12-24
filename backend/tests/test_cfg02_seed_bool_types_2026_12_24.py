"""CFG-02: bool seed rows must carry real bool defaults (not 'false')."""
from backend.shared.helpers.settings import SEEDS, _serialise


def test_all_bool_seeds_have_bool_defaults():
    bad = [r[1] for r in SEEDS if r[2] == "bool"
           and (not isinstance(r[3], bool)
                or (len(r) > 7 and r[7] is not None and not isinstance(r[7], bool)))]
    assert bad == []


def test_dev_active_seed_serialises_false():
    row = next(r for r in SEEDS if r[1] == "execution.dev_active")
    assert row[3] is False
    assert _serialise(row[3], "bool") == "false"
