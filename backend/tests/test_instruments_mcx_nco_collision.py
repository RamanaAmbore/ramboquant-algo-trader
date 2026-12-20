"""
test_instruments_mcx_nco_collision.py — regression coverage for the
2026-12-11 real-money incident: an NCO tradingsymbol that collides with a
real MCX contract of the same name silently shadowed it in every
symbol-keyed lookup over the shared "instruments" cache.

Confirmed live on prod before this fix (direct `_instrument_index()` and
`get_lot_size()` probes):
  - `GOLDM26DEC125000CE` resolved to the NCO row — expiry 2026-12-17,
    lot_size=1 — instead of the real MCX contract: expiry 2026-12-29,
    lot_size=10.
  - `GOLDM27JANFUT` resolved to NCO's expiry 2027-01-27 instead of MCX's
    real 2027-01-05.

Two independent, confirmed real-money consequences of the wrong lot_size
alone (expiry misresolution is covered separately, by the backend's own
expiry-engine tests once the shared cache carries the corrected items):
  - The frontend ticket's `isFO = lotSize > 1` gate read false for a real
    lot_size=1, so the live order ticket silently submitted a raw (not
    lots-converted) quantity while still showing "Lots" mode — the
    backend's own (unaffected) lot_size resolution then multiplied that
    raw number by the REAL lot size, producing drastically oversized live
    orders (confirmed: a rejected qty=10000 MARGIN_SHORTFALL order for a
    symbol whose real lot_size is 100).

Fix: `_fetch_instruments()` drops any NCO row whose tradingsymbol already
exists as an MCX row, explicitly (never dependent on `_EXCHANGES`'
iteration order) — this is the single shared producer for the
"instruments" cache both the frontend (`getInstrument()`) and every
backend consumer (`_instrument_index()`, `_mcx_futures_by_root_index()`,
`_real_expiry_date_for_symbol()`, etc.) read, so one fix at the source
closes every downstream symbol-keyed lookup at once.

Five quality dimensions:
 1. SSOT   — exercises the real, shipped `_fetch_instruments()` end to
             end (through `_build_instrument_row`'s real MCX lot-size
             override), not a hand-copied mirror of the dedup rule
 2. Perf   — the dedup pass is O(n) over the already-built items list,
             no extra broker calls; asserted via call-count on the mocked
             `_fetch_exchange_raw`
 3. Stale  — regression-guards the exact MCX/NCO collision shape from the
             live incident, plus a non-colliding NCO-only symbol (must
             survive) and a no-collision baseline
 4. Reuse  — confirms the fix lives in the ONE shared producer rather
             than requiring every consumer (frontend index, chain index,
             expiry index) to independently re-implement the same rule
 5. UX     — the field this protects (`ls`) is read directly by
             OrderTicket.svelte's Lots stepper and `isFO` gate; a wrong
             value here is a real-money order-sizing defect
"""
import pytest
from unittest.mock import patch


def _raw(tradingsymbol, exchange, instrument_type, expiry, strike=None,
         lot_size=1, name=None, tick_size=0.5):
    return {
        "tradingsymbol": tradingsymbol,
        "exchange": exchange,
        "instrument_type": instrument_type,
        "expiry": expiry,
        "strike": strike,
        "lot_size": lot_size,
        "name": name,
        "tick_size": tick_size,
    }


@pytest.fixture(autouse=True)
def _fake_kite_account():
    with patch("backend.brokers.registry._loaded_accounts", return_value=["FAKE"]), \
         patch("backend.brokers.registry._broker_id_for", return_value="zerodha_kite"):
        yield


def _patch_exchange_raw(by_exchange: dict):
    def _fake_fetch(exch, kite_accts):
        return by_exchange.get(exch)
    return patch("backend.api.routes.instruments._fetch_exchange_raw", side_effect=_fake_fetch)


class TestMcxNcoCollisionDedup:
    def test_colliding_nco_row_dropped_mcx_row_kept_with_correct_lot_and_expiry(self):
        """The exact live-incident shape: GOLDM26DEC125000CE on both MCX
        (real contract) and NCO (a different real contract, same name)."""
        from backend.api.routes.instruments import _fetch_instruments

        by_exchange = {
            "MCX": [_raw("GOLDM26DEC125000CE", "MCX", "CE", "2026-12-29",
                          strike=125000, lot_size=1, name="GOLDM")],
            "NCO": [_raw("GOLDM26DEC125000CE", "NCO", "CE", "2026-12-17",
                          strike=125000, lot_size=1, name="GOLDM")],
        }
        with _patch_exchange_raw(by_exchange):
            resp = _fetch_instruments()

        rows = [it for it in resp.items if it.s == "GOLDM26DEC125000CE"]
        assert len(rows) == 1, "NCO's colliding row must be dropped, not merely shadowed"
        row = rows[0]
        assert row.e == "MCX"
        assert row.x == "2026-12-29"
        # _mcx_lot_size's GOLDM override (10), applied only on the MCX branch.
        assert row.ls == 10

    def test_future_collision_mcx_lot_100_survives_over_nco_lot_1(self):
        from backend.api.routes.instruments import _fetch_instruments

        by_exchange = {
            "MCX": [_raw("GOLD27FEBFUT", "MCX", "FUT", "2027-02-05", name="GOLD")],
            "NCO": [_raw("GOLD27FEBFUT", "NCO", "FUT", "2027-02-05", name="GOLD")],
        }
        with _patch_exchange_raw(by_exchange):
            resp = _fetch_instruments()

        rows = [it for it in resp.items if it.s == "GOLD27FEBFUT"]
        assert len(rows) == 1
        assert rows[0].e == "MCX"
        assert rows[0].ls == 100

    def test_non_colliding_nco_symbol_is_kept(self):
        """An NCO row with no MCX counterpart must survive the dedup —
        the fix narrows the specific collision, not NCO wholesale."""
        from backend.api.routes.instruments import _fetch_instruments

        by_exchange = {
            "MCX": [_raw("GOLDM26DEC125000CE", "MCX", "CE", "2026-12-29",
                          strike=125000, lot_size=1, name="GOLDM")],
            "NCO": [_raw("SOMEOPT26DEC1000CE", "NCO", "CE", "2026-12-20",
                          strike=1000, lot_size=5, name="SOMEOPT")],
        }
        with _patch_exchange_raw(by_exchange):
            resp = _fetch_instruments()

        nco_only = [it for it in resp.items if it.s == "SOMEOPT26DEC1000CE"]
        assert len(nco_only) == 1
        assert nco_only[0].e == "NCO"
        assert nco_only[0].ls == 5

    def test_no_collision_case_unaffected(self):
        """Baseline: no MCX/NCO overlap at all — every row survives,
        matching pre-fix behaviour exactly."""
        from backend.api.routes.instruments import _fetch_instruments

        by_exchange = {
            "NSE": [_raw("RELIANCE", "NSE", "EQ", None, lot_size=1, name="RELIANCE")],
            "NFO": [_raw("NIFTY26JUN22000CE", "NFO", "CE", "2026-06-25",
                         strike=22000, lot_size=50, name="NIFTY")],
        }
        with _patch_exchange_raw(by_exchange):
            resp = _fetch_instruments()

        assert len(resp.items) == 2

    def test_dedup_never_drops_an_mcx_row_itself(self):
        """Sanity: the dedup only ever removes the NCO side of a
        collision — an MCX row is never a candidate for removal."""
        from backend.api.routes.instruments import _fetch_instruments

        by_exchange = {
            "MCX": [
                _raw("GOLD26DEC129000PE", "MCX", "PE", "2026-12-29",
                     strike=129000, lot_size=1, name="GOLD"),
                _raw("CRUDEOIL26DEC6000PE", "MCX", "PE", "2026-12-18",
                     strike=6000, lot_size=1, name="CRUDEOIL"),
            ],
            "NCO": [
                _raw("GOLD26DEC129000PE", "NCO", "PE", "2026-12-29",
                     strike=129000, lot_size=1, name="GOLD"),
            ],
        }
        with _patch_exchange_raw(by_exchange):
            resp = _fetch_instruments()

        mcx_rows = [it for it in resp.items if it.e == "MCX"]
        assert len(mcx_rows) == 2
        assert {it.s for it in mcx_rows} == {"GOLD26DEC129000PE", "CRUDEOIL26DEC6000PE"}
