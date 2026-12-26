"""#117 (G7): slightly out-of-the-money legs are closed as 'ITM+buffer'.

Characterisation: with the buffer off (0) a leg just past the strike reads
ATM and is not flagged. With the buffer on it reads ITM+buffer and is flagged
on MCX and NFO. Netting stays MCX only and a buffer leg follows the NTM rule
(mirror contract only), so it can never cancel a real ITM leg.
"""
from datetime import date
from unittest.mock import patch

import pytest

from backend.api.algo import expiry_itm_buffer as ib
from backend.api.algo.expiry import ExpiryEngine, FuturePosition, OptionPosition

STRIKE = 100000.0


def _engine():
    eng = ExpiryEngine.__new__(ExpiryEngine)
    eng._ntm_buffer = 2.0
    return eng


def _opt(typ, qty, spot, strike=STRIKE, exchange="MCX", underlying="GOLD", acct="ZX0000"):
    return OptionPosition(
        account=acct, tradingsymbol=f"{underlying}26DEC{int(strike)}{typ}", exchange=exchange,
        instrument_type=typ, underlying=underlying, strike=float(strike),
        expiry=date(2026, 12, 31), quantity=qty, product="NRML", ltp=1.0, underlying_ltp=spot)


def _settings(pct=None, overrides=""):
    def _gf(key, default=0.0):
        return pct if (key == "expiry.itm_buffer_pct" and pct is not None) else default

    def _gs(key, default=""):
        return overrides if key == "expiry.itm_buffer_pct_overrides" else default
    return patch.multiple("backend.shared.helpers.settings", get_float=_gf, get_string=_gs)


def _label(typ, spot, **kw):
    return _engine()._classify_moneyness(_opt(typ, 1, spot, **kw))


# ---- pure ladder -----------------------------------------------------------

@pytest.mark.parametrize("diff,expected", [
    (2.01, "ITM"), (2.0, "NTM"), (0.01, "NTM"),
    (0.0, "ITM+buffer"), (-0.49, "ITM+buffer"), (-0.5, "ITM+buffer"),   # edge inclusive
    (-0.5001, "OTM"), (-3.0, "OTM"),
])
def test_ladder_with_default_buffer(diff, expected):
    assert ib.classify_diff_pct(diff, 2.0, 0.5) == expected


def test_characterise_buffer_off_is_the_old_ladder():
    assert ib.classify_diff_pct(0.0, 2.0, 0.0) == "ATM"
    assert ib.classify_diff_pct(-0.3, 2.0, 0.0) == "ATM"
    assert ib.classify_diff_pct(-0.5, 2.0, 0.0) == "OTM"
    assert ib.classify_diff_pct(1.0, 2.0, 0.0) == "NTM"


def test_small_buffer_keeps_the_atm_label_outside_it():
    assert ib.classify_diff_pct(-0.2, 2.0, 0.2) == "ITM+buffer"
    assert ib.classify_diff_pct(-0.3, 2.0, 0.2) == "ATM"


# ---- engine classifier: CE and PE, edge / inside / outside ------------------

@pytest.mark.parametrize("typ,spot,expected", [
    ("CE", 99500.0, "ITM+buffer"),    # exactly 0.5% below the strike
    ("CE", 99600.0, "ITM+buffer"),    # just inside
    ("CE", 99499.0, "OTM"),           # just outside
    ("CE", 100000.0, "ITM+buffer"),   # at the strike
    ("CE", 100100.0, "NTM"),
    ("CE", 103000.0, "ITM"),
    ("PE", 100500.0, "ITM+buffer"),   # exactly 0.5% above the strike
    ("PE", 100400.0, "ITM+buffer"),
    ("PE", 100501.0, "OTM"),
    ("PE", 99900.0, "NTM"),
    ("PE", 97000.0, "ITM"),
])
def test_engine_classifier_boundaries(typ, spot, expected):
    with _settings():
        assert _label(typ, spot) == expected


def test_unknown_spot_is_still_unknown():
    with _settings():
        assert _label("CE", 0.0) == "UNKNOWN"


def test_default_is_half_a_percent_and_values_are_clamped():
    with _settings():
        assert ib.buffer_pct_for("GOLD") == 0.5
    with _settings(pct=99.0):
        assert ib.buffer_pct_for("GOLD") == ib.MAX_BUFFER_PCT
    with _settings(pct=-1.0):
        assert ib.buffer_pct_for("GOLD") == 0.0


def test_per_underlying_override():
    with _settings(overrides='{"gold": 0.2, "NIFTY": 1.0, "BAD": "x"}'):
        assert ib.buffer_pct_for("GOLD") == 0.2
        assert ib.buffer_pct_for("NIFTY") == 1.0
        assert ib.buffer_pct_for("GOLDM") == 0.5          # no override: global
        assert ib.buffer_pct_for("BAD") == 0.5            # invalid value: global
        assert _label("CE", 99600.0) == "ATM"             # GOLD 0.4% out, band 0.2: not closed
        assert _label("CE", 99600.0, underlying="GOLDM") == "ITM+buffer"
        assert _label("CE", 99100.0, underlying="NIFTY", exchange="NFO") == "ITM+buffer"


def test_broken_override_json_falls_back_to_the_global_value():
    with _settings(pct=0.3, overrides="{not json"), patch.object(ib.logger, "warning") as warn:
        assert ib.buffer_pct_for("GOLD") == 0.3
    assert warn.call_count == 1 and "EXPIRY-ITM-BUFFER" in warn.call_args.args[0]


def test_unreadable_setting_is_logged_and_keeps_the_buffer_on():
    with patch("backend.shared.helpers.settings.get_float", side_effect=RuntimeError("db")), \
         patch.object(ib.logger, "warning") as warn:
        assert ib.buffer_pct_for("GOLD") == ib.DEFAULT_BUFFER_PCT > 0
        assert _label("CE", 99700.0) == "ITM+buffer"      # still closed
    assert warn.call_count == 2


# ---- close decision: long and short, MCX and NFO ----------------------------

@pytest.mark.parametrize("exchange,underlying", [("MCX", "GOLD"), ("NFO", "NIFTY")])
@pytest.mark.parametrize("typ,spot", [("CE", 99700.0), ("PE", 100300.0)])
@pytest.mark.parametrize("qty", [1, -1])
def test_buffer_leg_is_flagged_for_close(exchange, underlying, typ, spot, qty):
    leg = _opt(typ, qty, spot, exchange=exchange, underlying=underlying)
    with _settings():
        _engine().classify_prepared([leg], [])
    assert leg.moneyness == "ITM+buffer" and leg.needs_close is True
    assert "ITM+buffer" in leg.close_reason


@pytest.mark.parametrize("exchange,underlying", [("MCX", "GOLD"), ("NFO", "NIFTY")])
def test_characterise_buffer_off_leaves_the_same_leg_open(exchange, underlying):
    leg = _opt("CE", -1, 99700.0, exchange=exchange, underlying=underlying)
    with _settings(pct=0.0):
        _engine().classify_prepared([leg], [])
    assert leg.moneyness == "ATM" and leg.needs_close is False


def test_leg_outside_the_buffer_is_not_flagged():
    leg = _opt("CE", -1, 99000.0)
    with _settings():
        _engine().classify_prepared([leg], [])
    assert leg.moneyness == "OTM" and leg.needs_close is False


# ---- netting: MCX only, buffer leg follows the NTM rule ---------------------

def test_buffer_leg_never_cancels_a_real_itm_leg_on_mcx():
    deep = _opt("CE", 1, 99700.0, strike=95000.0)        # long CE, deep ITM
    buf = _opt("CE", -1, 99700.0)                        # short CE, 0.3% out
    with _settings():
        _engine().classify_prepared([deep, buf], [])
    assert (deep.moneyness, buf.moneyness) == ("ITM", "ITM+buffer")
    assert deep.needs_close and buf.needs_close
    assert (deep.residual_qty, buf.residual_qty) == (1, -1)


def test_buffer_leg_nets_against_its_own_mirror_contract():
    a, b = _opt("CE", 2, 99700.0), _opt("CE", -2, 99700.0)
    with _settings():
        _engine().classify_prepared([a, b], [])
    assert a.moneyness == b.moneyness == "ITM+buffer"
    assert not a.needs_close and not b.needs_close


def test_buffer_leg_takes_no_futures_partner():
    leg = _opt("CE", 1, 99700.0)
    fut = FuturePosition(account="ZX0000", tradingsymbol="GOLD27FEBFUT", underlying="GOLD",
                         quantity=-1, product="NRML")
    with _settings(), patch("backend.api.algo.expiry._future_matches_option_devolvement",
                            return_value=True):
        _engine().classify_prepared([leg], [fut])
    assert leg.needs_close and leg.residual_qty == 1


def test_nfo_is_not_netted_even_for_a_mirror_pair():
    a = _opt("CE", 1, 99700.0, exchange="NFO", underlying="NIFTY")
    b = _opt("CE", -1, 99700.0, exchange="NFO", underlying="NIFTY")
    with _settings():
        _engine().classify_prepared([a, b], [])
    assert a.needs_close and b.needs_close


def test_alert_line_marks_the_buffer_leg():
    from backend.api.algo.agent_engine_rich_alert import _v2_expiry_account_lines
    buf, itm = _opt("CE", -1, 99700.0), _opt("CE", 1, 99700.0, strike=95000.0)
    with _settings():
        _engine().classify_prepared([buf, itm], [])
    text = "\n".join(_v2_expiry_account_lines([buf, itm]))
    assert "GOLD26DEC100000CE (ITM+buffer)" in text
    assert "GOLD26DEC95000CE (ITM+buffer)" not in text and "GOLD26DEC95000CE" in text


def test_seeded_with_the_in_code_default():
    from backend.shared.helpers.expiry_seeds import EXPIRY_SEEDS
    by = {s[1]: s for s in EXPIRY_SEEDS}
    assert by["expiry.itm_buffer_pct"][3] == ib.DEFAULT_BUFFER_PCT
    assert by["expiry.itm_buffer_pct"][6]["max"] == ib.MAX_BUFFER_PCT
    assert by["expiry.itm_buffer_pct_overrides"][2] == "string"
