"""#110 G15: the risk-alert netting (classify_from_context) priced theta to the
parser's guessed expiry. Once that guess was in the past (GOLD: guess 25 Dec,
real 31 Dec) theta was 0 and the |theta| tie-break of the netting priority was
lost. It now uses the instrument's real expiry, the guess only on a cache miss."""
from __future__ import annotations

from datetime import date, datetime, timezone
from types import SimpleNamespace
from unittest.mock import patch

from backend.api.algo.expiry import classify_from_context

_SYM = "GOLD26DEC125000CE"
_REAL, _GUESS = date(2026, 12, 31), date(2026, 12, 25)
_NOW = datetime(2026, 12, 31, 6, 0, tzinfo=timezone.utc)  # 11:30 IST on expiry day


def _classify(cache):
    row = {"tradingsymbol": _SYM, "exchange": "MCX", "account": "A1",
           "quantity": 1, "product": "NRML"}
    with patch("backend.api.cache.peek_stale", return_value=cache):
        return classify_from_context([row], [row], {"GOLD": 126000.0}, now=_NOW)[0]


def test_theta_is_priced_to_the_real_expiry():
    inst = SimpleNamespace(s=_SYM, u="GOLD", e="MCX", t="CE", x=_REAL.isoformat())
    leg = _classify(SimpleNamespace(items=[inst]))
    assert leg.expiry == _REAL
    assert leg.theta != 0.0


def test_cold_instruments_cache_falls_back_to_the_guess():
    assert _classify(None).expiry == _GUESS
