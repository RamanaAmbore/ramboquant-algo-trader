"""#115 (G5): the devolvement backfill picks candidates by the REAL expiry.

The older fixtures in test_expiry_devolve_backfill.py take their target date
from the same parser the code used, so they could not see the gap. Here the
real date (GOLD Dec 2026 options: 31 Dec) differs from the parser's guess.
"""
from datetime import date
from unittest.mock import patch

from backend.api.algo.daily_snapshot import _edb_mcx_expiring_accounts
from backend.api.algo.derivatives import parse_tradingsymbol

SYM = "GOLD26DEC130000CE"
REAL = date(2026, 12, 31)
GUESS = parse_tradingsymbol(SYM)["expiry"]
ROWS = [("ACC1", SYM, 1), ("ACC1", "GOLD26DEC130000PE", -1), ("ACC2", SYM, 0)]


def _real(mapping):
    return patch("backend.api.algo.grammar._real_expiry_date_for_symbol",
                 side_effect=lambda s: mapping.get(s))


def test_fixture_is_not_circular():
    assert GUESS != REAL, "the parser guess must differ from the real expiry for this test"


def test_real_expiry_day_finds_the_candidates():
    with _real({SYM: REAL, "GOLD26DEC130000PE": REAL}):
        assert _edb_mcx_expiring_accounts(ROWS, REAL) == {"ACC1": [SYM, "GOLD26DEC130000PE"]}


def test_parser_guess_day_finds_nothing_when_the_real_date_is_known():
    with _real({SYM: REAL, "GOLD26DEC130000PE": REAL}):
        assert _edb_mcx_expiring_accounts(ROWS, GUESS) == {}


def test_cache_miss_falls_back_to_the_parser_date():
    with _real({}):
        assert _edb_mcx_expiring_accounts(ROWS, GUESS) == {"ACC1": [SYM, "GOLD26DEC130000PE"]}
        assert _edb_mcx_expiring_accounts(ROWS, REAL) == {}


def test_flat_and_non_option_rows_stay_excluded():
    with _real({SYM: REAL, "GOLD27FEBFUT": REAL}):
        assert _edb_mcx_expiring_accounts([("A", SYM, 0), ("A", "GOLD27FEBFUT", 1)], REAL) == {}
