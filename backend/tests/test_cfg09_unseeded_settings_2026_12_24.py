"""CFG-09: read-but-unseeded settings are seeded with call-site defaults."""
import pathlib
from backend.shared.helpers import settings as S

ROOT = pathlib.Path(__file__).resolve().parents[1]


def _seed(key):
    rows = [r for r in S.SEEDS if r[1] == key]
    assert len(rows) == 1, f"{key} must be seeded exactly once"
    return rows[0]


def test_margin_blocks_placement_seed_matches_call_site():
    assert _seed("preflight.margin_blocks_placement")[3] is False
    assert _seed("preflight.margin_blocks_placement")[2] == "bool"
    src = (ROOT / "api/algo/actions_preflight.py").read_text()
    assert '_get_bool("preflight.margin_blocks_placement", False)' in src


def test_auto_release_poll_seed_matches_call_site():
    assert _seed("hold.agent_close_auto_release_poll_seconds")[3] == 30
    src = (ROOT / "api/background_tasks/order_tasks.py").read_text()
    assert 'get_int("hold.agent_close_auto_release_poll_seconds", 30)' in src


def test_settled_offset_seed_matches_call_site():
    from backend.api.algo import market_lifecycle as ml
    assert _seed("market_lifecycle.settled_offset_min")[3] == ml._DEFAULT_SETTLED_OFFSET_MIN == 15


def test_order_poll_seed_matches_call_site(monkeypatch):
    from backend.api.algo import order_poll
    for k in ("orders.order_poll_seconds", "performance.refresh_interval"):
        monkeypatch.delitem(S._CACHE, k, raising=False)
    monkeypatch.setitem(S._CACHE, "performance.refresh_interval",
                        str(_seed("performance.refresh_interval")[3]))
    assert _seed("orders.order_poll_seconds")[3] == order_poll._order_poll_interval_seconds()
