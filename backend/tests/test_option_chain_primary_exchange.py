"""
Option chains are built from one exchange only.

MCX and NCO both list options under the same root names (GOLDM, SILVERM,
COPPER, ZINC, ...) on different expiry calendars and lot sizes. The
2026-12-11 collision fix in `instruments.py` drops an NCO row only when its
full tradingsymbol matches an MCX row; NCO contracts with their own names
stay in the cache. Before this fix both chain builders scanned by root
alone, so the GOLDM chain listed NCO's 17 Dec / 15 Jan expiries next to
MCX's 29 Dec / 29 Jan ones, and picking one built an NCO contract.

Expiries below are the real live values observed on 2026-12-12.
"""

from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import patch

import pytest

from backend.api.routes.instruments import Instrument, InstrumentsResponse
from backend.api.routes.options import _chain_quotes_build_sym_map
from backend.api.routes.options_helpers import (
    _chain_snapshot_instruments,
    chain_primary_exchange,
)


def _opt(sym, exch, t, strike, expiry, ls, und="GOLDM"):
    return Instrument(s=sym, e=exch, t=t, ls=ls, ts=0.5, u=und, x=expiry, k=strike)


def _resp(items):
    return InstrumentsResponse(cycle_date="2026-12-12", count=len(items), items=items)


@pytest.fixture
def goldm_mcx_and_nco():
    """GOLDM options on both exchanges, as the cache holds them after the
    MCX/NCO name-collision drop: MCX rows plus NCO rows whose names are
    unique to NCO (NCO-only strikes and expiries)."""
    return _resp([
        # MCX: real GOLDM option expiry 2026-12-29, lot size 10
        _opt("GOLDM26DEC140000CE", "MCX", "CE", 140000.0, "2026-12-29", 10),
        _opt("GOLDM26DEC140000PE", "MCX", "PE", 140000.0, "2026-12-29", 10),
        _opt("GOLDM27JAN140000CE", "MCX", "CE", 140000.0, "2027-01-29", 10),
        # NCO-only contracts: own expiries, lot size 1
        _opt("GOLDM26DEC140100CE", "NCO", "CE", 140100.0, "2026-12-17", 1),
        _opt("GOLDM27JAN140100PE", "NCO", "PE", 140100.0, "2027-01-15", 1),
        # NCO contract on a date MCX also uses, at a strike MCX lists:
        # must never replace the MCX cell.
        _opt("GOLDM26DEC140000CE1", "NCO", "CE", 140000.0, "2026-12-29", 1),
    ])


class TestChainPrimaryExchange:
    def test_mcx_beats_nco(self):
        assert chain_primary_exchange(["NCO", "MCX"]) == "MCX"

    def test_nfo_beats_bfo_and_cds_beats_bcd(self):
        assert chain_primary_exchange({"BFO": 1, "NFO": 1}) == "NFO"
        assert chain_primary_exchange(["BCD", "CDS"]) == "CDS"

    def test_single_exchange_is_kept_even_if_low_priority(self):
        # An NCO-only root must still get its chain.
        assert chain_primary_exchange(["NCO"]) == "NCO"
        assert chain_primary_exchange(["BFO"]) == "BFO"

    def test_empty_returns_none(self):
        assert chain_primary_exchange([]) is None


class TestChainQuotesBuildSymMap:
    def test_expiry_list_excludes_nco_dates(self, goldm_mcx_and_nco):
        with patch("backend.api.routes.options.date") as d:
            d.today.return_value = __import__("datetime").date(2026, 12, 12)
            _, expiries = _chain_quotes_build_sym_map(goldm_mcx_and_nco, "GOLDM", "")
        assert expiries == ["2026-12-29", "2027-01-29"]

    def test_strike_cells_are_mcx_contracts(self, goldm_mcx_and_nco):
        with patch("backend.api.routes.options.date") as d:
            d.today.return_value = __import__("datetime").date(2026, 12, 12)
            strikes, _ = _chain_quotes_build_sym_map(
                goldm_mcx_and_nco, "GOLDM", "2026-12-29")
        assert set(strikes) == {140000.0}
        ce = strikes[140000.0]["CE"]
        assert ce == {"sym": "GOLDM26DEC140000CE", "ls": 10, "e": "MCX"}
        assert strikes[140000.0]["PE"]["e"] == "MCX"

    def test_nco_only_expiry_returns_no_strikes(self, goldm_mcx_and_nco):
        with patch("backend.api.routes.options.date") as d:
            d.today.return_value = __import__("datetime").date(2026, 12, 12)
            strikes, _ = _chain_quotes_build_sym_map(
                goldm_mcx_and_nco, "GOLDM", "2026-12-17")
        assert strikes == {}

    def test_nco_only_root_still_builds(self):
        resp = _resp([
            _opt("XYZ26DEC100CE", "NCO", "CE", 100.0, "2026-12-17", 1, und="XYZ"),
        ])
        with patch("backend.api.routes.options.date") as d:
            d.today.return_value = __import__("datetime").date(2026, 12, 12)
            strikes, expiries = _chain_quotes_build_sym_map(resp, "XYZ", "2026-12-17")
        assert expiries == ["2026-12-17"]
        assert strikes[100.0]["CE"]["e"] == "NCO"

    def test_unknown_root_returns_empty(self, goldm_mcx_and_nco):
        assert _chain_quotes_build_sym_map(goldm_mcx_and_nco, "NOPE", "") == ({}, [])


class TestChainSnapshotInstruments:
    @pytest.mark.asyncio
    async def test_snapshot_uses_mcx_contracts_only(self, goldm_mcx_and_nco):
        with patch("backend.api.cache.peek", return_value=goldm_mcx_and_nco):
            sym_by_strike, atm, window = await _chain_snapshot_instruments(
                "GOLDM", "2026-12-29", 140000.0, 5)
        assert sym_by_strike == {
            140000.0: {"CE": "GOLDM26DEC140000CE", "PE": "GOLDM26DEC140000PE"},
        }
        assert atm == 140000.0
        assert window == [140000.0]

    @pytest.mark.asyncio
    async def test_snapshot_nco_only_expiry_is_kept_when_mcx_has_none(self, goldm_mcx_and_nco):
        # The snapshot is per (underlying, expiry); on an NCO-only date the
        # only exchange present is NCO, so it is used rather than blanking.
        with patch("backend.api.cache.peek", return_value=goldm_mcx_and_nco):
            sym_by_strike, _, _ = await _chain_snapshot_instruments(
                "GOLDM", "2026-12-17", 140100.0, 5)
        assert sym_by_strike == {140100.0: {"CE": "GOLDM26DEC140100CE", "PE": ""}}

    @pytest.mark.asyncio
    async def test_rows_without_exchange_still_work(self):
        # Legacy fixtures/objects without an `e` attribute group as one exchange.
        items = [SimpleNamespace(s="NIFTY26DEC24000CE", u="NIFTY", x="2026-12-31",
                                 t="CE", k=24000.0)]
        resp = SimpleNamespace(items=items)
        with patch("backend.api.cache.peek", return_value=resp):
            sym_by_strike, _, _ = await _chain_snapshot_instruments(
                "NIFTY", "2026-12-31", 24000.0, 5)
        assert sym_by_strike == {24000.0: {"CE": "NIFTY26DEC24000CE", "PE": ""}}
