"""#43: manual tickets, agent orders, the sweep and the expiry engine all read the admin chase
settings through ONE accessor (chase_tiers.build_chase_config)."""
import pytest

from backend.api.algo import chase_tiers as ct
from backend.api.algo.chase import ChaseConfig

KEYS = {"algo.chase_interval_seconds": 40, "algo.aggression_step": 0.2, "algo.max_attempts": 10,
        "algo.chase_rejection_backoff_seconds": 7}


@pytest.fixture
def settings(monkeypatch):
    vals = dict(KEYS)
    import backend.shared.helpers.settings as st
    monkeypatch.setattr(st, "get_int", lambda k, d=0: int(vals.get(k, d)))
    monkeypatch.setattr(st, "get_float", lambda k, d=0.0: float(vals.get(k, d)))
    return vals


@pytest.fixture
def defaults(monkeypatch):
    import backend.shared.helpers.settings as st
    monkeypatch.setattr(st, "get_int", lambda k, d=0: d)
    monkeypatch.setattr(st, "get_float", lambda k, d=0.0: d)


def test_defaults_reproduce_the_old_table_exactly(defaults):
    for lvl, row in ct.CHASE_TIERS.items():
        assert ct.tier_numbers(lvl) == row


def test_dataclass_defaults_equal_med_row():
    d = ChaseConfig()
    med = ct.CHASE_TIERS["med"]
    assert (d.interval_seconds, d.aggression_step, d.max_attempts) == (
        med["interval_seconds"], med["aggression_step"], med["max_attempts"])


def test_admin_edit_moves_every_tier(settings):
    assert ct.tier_numbers("med") == {"interval_seconds": 40, "aggression_step": 0.2, "max_attempts": 10}
    assert ct.tier_numbers("low") == {"interval_seconds": 60, "aggression_step": 0.1, "max_attempts": 15}
    assert ct.tier_numbers("high") == {"interval_seconds": 20, "aggression_step": 0.5, "max_attempts": 5}


def test_manual_ticket_path_reads_settings(settings):
    from backend.api.routes.orders_helpers import _live_chase_config
    cfg = _live_chase_config("high", intent="close", product="MIS")
    assert (cfg.interval_seconds, cfg.aggression_step, cfg.max_attempts) == (20, 0.5, 5)
    assert cfg.level == "high" and cfg.intent == "close" and cfg.product == "MIS"
    assert cfg.rejection_backoff_seconds == 7


def test_agent_close_default_sweep_and_expiry_read_settings(settings):
    from backend.api.algo.chase_poll import _chase_default_cfg
    sweep = _chase_default_cfg()
    agent = ct.build_chase_config("med", exchange="MCX", product="NRML", intent="close")
    for c in (sweep, agent):
        assert (c.interval_seconds, c.aggression_step, c.max_attempts) == (40, 0.2, 10)
    assert agent.exchange == "MCX" and agent.intent == "close" and agent.level is None


def test_expiry_engine_chase_cfg_matches_accessor(settings):
    from backend.api.algo.expiry import ExpiryEngine
    eng = ExpiryEngine.__new__(ExpiryEngine)
    import inspect
    assert 'build_chase_config("med")' in inspect.getsource(ExpiryEngine.__init__)


def test_malformed_value_is_low_for_every_caller(defaults):
    assert ct.resolve_chase_tier("turbo")[0] == "low"
    assert ct.resolve_chase_tier(None)[0] == "low"
    assert ct.build_chase_config("turbo").interval_seconds == 30  # low


def test_hold_floor_follows_settings(settings):
    from backend.api.algo.order_hold import _floor_minutes_for_tier
    assert _floor_minutes_for_tier("high") == (20 * 5) / 60.0 + 1.0
