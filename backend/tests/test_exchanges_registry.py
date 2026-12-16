"""
Canonical exchange registry (`backend/shared/exchanges.py`) — Sprint 0+1 of
`docs/audits/BACKLOG_COUNTRY_CODE_EXCHANGE.md`.

Pins:
  - `ALL_EXCHANGES` is the full 8-exchange superset (documents the
    `instruments.py` widening from 5 to 8).
  - `FO_EXCHANGES` is the confirmed 6-exchange UNION of the two pre-existing
    `_FO_EXCHANGES` tuples (`orders_place.py` + `actions_preflight.py`),
    INCLUDING "BCD" (documents the `actions_preflight.py` safety-gap fix) —
    a STRICT SUBSET of `ALL_EXCHANGES`, not the full 8 (NSE/BSE are equity
    cash, not F&O).
  - `COMMODITY_EXCHANGES` matches the pre-existing `base.py:_MCX_EXCHANGES`.
  - `segment`/`is_fo`/`is_commodity` agree with
    `agent_engine.py:_EXCHANGE_TO_SEGMENT` for every code it maps, and with
    the pre-existing consumer constants this registry replaces.
  - Every consumer (`orders_helpers.py`, `instruments.py`, `orders_place.py`,
    `actions_preflight.py`, `base.py`) is wired to the registry, not a
    re-hardcoded literal.
"""

from __future__ import annotations

import pytest

from backend.shared.exchanges import (
    ALL_EXCHANGES,
    COMMODITY_EXCHANGES,
    EXCHANGE_PRIORITY,
    EXCHANGES,
    ExchangeSpec,
    FO_EXCHANGES,
    exchange_priority_rank,
    segment_for_exchange,
)

# The confirmed-correct 8-exchange superset — hand-verified against the
# pre-existing, already-correct `orders_helpers.py:_EXCHANGES` set.
_EXPECTED_ALL = {"NSE", "BSE", "NFO", "CDS", "MCX", "BFO", "NCO", "BCD"}

# The confirmed UNION of the two pre-existing `_FO_EXCHANGES` tuples:
#   orders_place.py:      ("NFO", "MCX", "CDS", "BFO", "BCD", "NCO")
#   actions_preflight.py: ("NFO", "MCX", "NCO", "CDS", "BFO")        <- missing BCD
# Union == {"NFO", "MCX", "CDS", "BFO", "BCD", "NCO"} — six exchanges, a
# STRICT SUBSET of _EXPECTED_ALL (excludes NSE, BSE).
_EXPECTED_FO = {"NFO", "MCX", "CDS", "BFO", "BCD", "NCO"}

_EXPECTED_COMMODITY = {"MCX", "NCO"}


class TestAllExchanges:
    def test_all_exchanges_is_the_8_exchange_superset(self):
        """Documents the `instruments.py` widening from its old 5-exchange
        literal (`NSE, NFO, BSE, MCX, CDS`) to the full registry."""
        assert set(ALL_EXCHANGES) == _EXPECTED_ALL

    def test_all_exchanges_has_no_duplicates(self):
        assert len(ALL_EXCHANGES) == len(set(ALL_EXCHANGES))

    def test_all_exchanges_is_a_tuple_not_a_set(self):
        """Deterministic order for the generated JSON/grammar-YAML artifact
        — a set's iteration order is hash-based and must never leak into a
        reviewable generated file."""
        assert isinstance(ALL_EXCHANGES, tuple)


class TestFoExchanges:
    def test_fo_exchanges_equals_the_confirmed_union_including_bcd(self):
        """Pins the `actions_preflight.py` safety fix: BCD orders used to
        skip G1 (LOT_MULTIPLE) and G2 (FAT_FINGER_5_LOT_CAP) entirely
        because that module's own local `_FO_EXCHANGES` tuple omitted it."""
        assert set(FO_EXCHANGES) == _EXPECTED_FO
        assert "BCD" in FO_EXCHANGES

    def test_fo_exchanges_is_a_strict_subset_of_all_exchanges(self):
        """FO_EXCHANGES is NOT the 8-exchange superset — NSE/BSE are
        equity cash, not F&O. A caller must never conflate the two views."""
        assert set(FO_EXCHANGES) < set(ALL_EXCHANGES)
        assert "NSE" not in FO_EXCHANGES
        assert "BSE" not in FO_EXCHANGES

    def test_fo_exchanges_has_no_duplicates(self):
        assert len(FO_EXCHANGES) == len(set(FO_EXCHANGES))


class TestCommodityExchanges:
    def test_commodity_exchanges_matches_base_mcx_exchanges(self):
        assert set(COMMODITY_EXCHANGES) == _EXPECTED_COMMODITY

    def test_commodity_exchanges_is_a_subset_of_fo_exchanges(self):
        """Every commodity (lot-denominated) exchange also trades F&O —
        MCX/NCO are futures/options only, never cash."""
        assert set(COMMODITY_EXCHANGES) <= set(FO_EXCHANGES)


class TestSegmentAgreement:
    """`segment` must agree with the pre-existing, already-correct
    `agent_engine.py:_EXCHANGE_TO_SEGMENT` for every code it maps — this
    registry must never introduce a second, independently-derived
    disagreement about which exchange belongs to which market segment."""

    def test_every_registry_segment_matches_exchange_to_segment(self):
        from backend.api.algo.agent_engine import _EXCHANGE_TO_SEGMENT

        assert set(_EXCHANGE_TO_SEGMENT) == set(EXCHANGES)
        for code, segment in _EXCHANGE_TO_SEGMENT.items():
            assert EXCHANGES[code].segment == segment, (
                f"{code}: registry says {EXCHANGES[code].segment!r}, "
                f"_EXCHANGE_TO_SEGMENT says {segment!r}"
            )

    @pytest.mark.parametrize("code,expected_segment", [
        ("NSE", "equity"), ("BSE", "equity"), ("NFO", "equity"),
        ("BFO", "equity"), ("CDS", "equity"), ("BCD", "equity"),
        ("MCX", "commodity"), ("NCO", "commodity"),
    ])
    def test_segment_for_exchange(self, code, expected_segment):
        assert segment_for_exchange(code) == expected_segment
        assert segment_for_exchange(code.lower()) == expected_segment  # case-insensitive

    def test_segment_for_exchange_unknown_code_returns_none(self):
        assert segment_for_exchange("XYZ") is None

    def test_segment_for_exchange_empty_or_none_returns_none(self):
        assert segment_for_exchange("") is None
        assert segment_for_exchange(None) is None


class TestExchangeSpecRow:
    def test_exchanges_dict_keyed_by_code(self):
        assert set(EXCHANGES) == _EXPECTED_ALL
        for code, spec in EXCHANGES.items():
            assert isinstance(spec, ExchangeSpec)
            assert spec.code == code

    def test_spec_is_frozen(self):
        spec = EXCHANGES["NSE"]
        with pytest.raises(Exception):
            spec.code = "XYZ"  # type: ignore[misc]

    @pytest.mark.parametrize("code,is_fo,is_commodity", [
        ("NSE", False, False), ("BSE", False, False),
        ("NFO", True, False), ("BFO", True, False),
        ("CDS", True, False), ("BCD", True, False),
        ("MCX", True, True), ("NCO", True, True),
    ])
    def test_is_fo_and_is_commodity_per_exchange(self, code, is_fo, is_commodity):
        spec = EXCHANGES[code]
        assert spec.is_fo is is_fo
        assert spec.is_commodity is is_commodity


class TestCountryCurrencyFields:
    """Sprint 3: country + currency are independent per-exchange fields."""

    def test_spec_fields(self):
        import dataclasses
        names = {f.name for f in dataclasses.fields(ExchangeSpec)}
        assert names == {"code", "segment", "is_fo", "is_commodity", "country", "currency", "demotion_class", "hours_group"}

    def test_every_exchange_is_in_inr_today(self):
        from backend.shared.exchanges import country_for_exchange, currency_for_exchange
        for code in _EXPECTED_ALL:
            assert EXCHANGES[code].country == "IN"
            assert EXCHANGES[code].currency == "INR"
            assert country_for_exchange(code) == "IN"
            assert currency_for_exchange(code) == "INR"

    def test_countries_derived_deduped(self):
        from backend.shared.exchanges import COUNTRIES
        assert COUNTRIES == ("IN",)

    def test_lookup_case_insensitive_and_unknown_none(self):
        from backend.shared.exchanges import country_for_exchange, currency_for_exchange
        assert country_for_exchange("mcx") == "IN"
        assert currency_for_exchange(" nse ") == "INR"
        for bad in ("XYZ", "", None):
            assert country_for_exchange(bad) is None
            assert currency_for_exchange(bad) is None

    def test_exchanges_for_country(self):
        from backend.shared.exchanges import ALL_EXCHANGES, exchanges_for_country
        assert exchanges_for_country("IN") == ALL_EXCHANGES
        assert exchanges_for_country("in") == ALL_EXCHANGES
        assert exchanges_for_country("XX") == ()
        assert exchanges_for_country("") == ()


class TestConsumerWiring:
    """Every hardcoded exchange tuple/set this round covers must be gone,
    replaced by a registry import — never a re-hardcoded literal that could
    independently drift again."""

    def test_orders_helpers_exchanges_sourced_from_registry(self):
        from backend.api.routes.orders_helpers import _EXCHANGES
        assert isinstance(_EXCHANGES, set)  # pinned by test_audit_fix_exchange_enum.py
        assert _EXCHANGES == set(ALL_EXCHANGES)

    def test_instruments_exchanges_sourced_from_registry_widened_to_8(self):
        from backend.api.routes.instruments import _EXCHANGES
        assert set(_EXCHANGES) == set(ALL_EXCHANGES)
        assert len(_EXCHANGES) == 8

    def test_orders_place_fo_exchanges_sourced_from_registry(self):
        from backend.api.routes.orders_place import _FO_EXCHANGES
        assert set(_FO_EXCHANGES) == _EXPECTED_FO

    def test_actions_preflight_imports_fo_exchanges_from_registry(self):
        import backend.api.algo.actions_preflight as apf
        assert apf.FO_EXCHANGES is FO_EXCHANGES
        assert "BCD" in apf.FO_EXCHANGES

    def test_base_mcx_exchanges_sourced_from_registry(self):
        from backend.brokers.base import _MCX_EXCHANGES
        assert _MCX_EXCHANGES == frozenset(COMMODITY_EXCHANGES)

    def test_actions_preflight_margin_segment_sourced_from_registry(self):
        """2026-12-14 — the OLD local `_EXCHANGE_SEGMENT` dict (which
        mapped CDS/BCD to a bogus "currency" wallet Kite's margins API
        does not have) is gone, replaced by `_preflight_margin_segment()`
        delegating to `segment_for_exchange()`."""
        import backend.api.algo.actions_preflight as apf
        from backend.shared.exchanges import segment_for_exchange

        assert not hasattr(apf, "_EXCHANGE_SEGMENT")
        for code in ALL_EXCHANGES:
            assert apf._preflight_margin_segment(code) == segment_for_exchange(code)
        # The real fix: CDS/BCD now resolve to "equity", the only wallet
        # Kite's margins API actually exposes for currency derivatives.
        assert apf._preflight_margin_segment("CDS") == "equity"
        assert apf._preflight_margin_segment("BCD") == "equity"


class TestBcdPreflightSafetyGapClosed:
    """The real, live behavior change this registry consolidation causes —
    acceptance criteria from `.claude/PLAN.md`: "a claim gets its own
    explicit new test, not a silent pass-through." Before this fix, a BCD
    order reached `_preflight_validate_lots()` and hit its own early-return
    (`exchange not in _FO_EXCHANGES`) before G1/G2 ever ran, because the
    local tuple there omitted "BCD" — despite the function's own docstring
    claiming G1 "applies uniformly to every F&O exchange." """

    @pytest.mark.asyncio
    async def test_bcd_non_lot_multiple_qty_is_now_blocked_by_g1(self, monkeypatch):
        from backend.api.algo import actions_preflight as apf

        async def _fake_get_lot_size(exchange, symbol):
            return 100

        monkeypatch.setattr(
            "backend.brokers.adapters.kite.get_lot_size", _fake_get_lot_size,
        )

        blockers, hard_stop = await apf._preflight_validate_lots(
            "BCD", "USDINR26DECFUT", 50, is_close=False,  # not a multiple of 100
        )

        codes = [b["code"] for b in blockers]
        assert "LOT_MULTIPLE" in codes, (
            f"G1 must fire for a BCD order with a non-multiple qty, got: {blockers}"
        )
        assert hard_stop is True

    @pytest.mark.asyncio
    async def test_bcd_clean_lot_multiple_qty_passes_g1(self, monkeypatch):
        from backend.api.algo import actions_preflight as apf

        async def _fake_get_lot_size(exchange, symbol):
            return 100

        monkeypatch.setattr(
            "backend.brokers.adapters.kite.get_lot_size", _fake_get_lot_size,
        )

        blockers, hard_stop = await apf._preflight_validate_lots(
            "BCD", "USDINR26DECFUT", 100, is_close=False,  # exactly 1 lot
        )

        codes = [b["code"] for b in blockers]
        assert "LOT_MULTIPLE" not in codes
        assert hard_stop is False

    @pytest.mark.asyncio
    async def test_bcd_over_fat_finger_cap_is_blocked_by_g2(self, monkeypatch):
        """Unlike MCX/NCO, BCD is NOT exempted from the 5-lot fat-finger
        cap — there is no route-level BCD size guard standing in for it."""
        from backend.api.algo import actions_preflight as apf

        async def _fake_get_lot_size(exchange, symbol):
            return 100

        monkeypatch.setattr(
            "backend.brokers.adapters.kite.get_lot_size", _fake_get_lot_size,
        )

        blockers, _hard_stop = await apf._preflight_validate_lots(
            "BCD", "USDINR26DECFUT", 600, is_close=False,  # 6 lots > 5-lot cap
        )

        codes = [b["code"] for b in blockers]
        assert "FAT_FINGER_5_LOT_CAP" in codes

    @pytest.mark.asyncio
    async def test_bcd_close_intent_still_exempt_from_fat_finger_cap(self, monkeypatch):
        """Mirrors every other F&O exchange's own close-intent exemption —
        a close must never be blocked by the 5-lot open-order cap."""
        from backend.api.algo import actions_preflight as apf

        async def _fake_get_lot_size(exchange, symbol):
            return 100

        monkeypatch.setattr(
            "backend.brokers.adapters.kite.get_lot_size", _fake_get_lot_size,
        )

        blockers, _hard_stop = await apf._preflight_validate_lots(
            "BCD", "USDINR26DECFUT", 600, is_close=True,
        )

        codes = [b["code"] for b in blockers]
        assert "FAT_FINGER_5_LOT_CAP" not in codes


class TestExchangePriority:
    """2026-12-11 (operator: "if you don't pick up exchange for
    commodities, mcx should win... there should be priority if the same
    symbol is listed in multiple exchanges"). `EXCHANGE_PRIORITY` makes
    the default-exchange-winner contract an explicit, documented, directly
    testable thing — not an implicit byproduct of `_REGISTRY`'s own array
    order, which exists for an unrelated reason (deterministic generated
    artifacts) and which the country-code backlog (S2-S9) is already
    flagged to edit."""

    def test_every_registry_exchange_has_a_rank(self):
        assert set(EXCHANGE_PRIORITY.keys()) == set(ALL_EXCHANGES)

    def test_ranks_are_unique_and_contiguous_from_zero(self):
        ranks = sorted(EXCHANGE_PRIORITY.values())
        assert ranks == list(range(len(ALL_EXCHANGES)))

    def test_mcx_outranks_nco_the_confirmed_real_collision_pair(self):
        """The one pair with a confirmed live collision (GOLD-family
        tradingsymbols existing as two different real contracts on MCX
        and NCO) — MCX must win."""
        assert exchange_priority_rank("MCX") < exchange_priority_rank("NCO")

    def test_nse_outranks_bse_equity(self):
        assert exchange_priority_rank("NSE") < exchange_priority_rank("BSE")

    def test_nfo_outranks_bfo_equity_options(self):
        assert exchange_priority_rank("NFO") < exchange_priority_rank("BFO")

    def test_cds_outranks_bcd_currency_derivatives(self):
        assert exchange_priority_rank("CDS") < exchange_priority_rank("BCD")

    def test_case_insensitive_like_every_other_lookup_in_this_module(self):
        assert exchange_priority_rank("mcx") == exchange_priority_rank("MCX")
        assert exchange_priority_rank(" mcx ") == exchange_priority_rank("MCX")

    def test_unknown_exchange_ranks_after_every_known_one(self):
        """An unrecognised code must never accidentally outrank a real
        exchange in a first-write-wins resolution."""
        rank = exchange_priority_rank("ZZZ_NOT_REAL")
        assert rank == len(EXCHANGE_PRIORITY)
        assert all(rank > exchange_priority_rank(code) for code in ALL_EXCHANGES)

    def test_empty_or_none_ranks_after_every_known_exchange(self):
        assert exchange_priority_rank("") == len(EXCHANGE_PRIORITY)
        assert exchange_priority_rank(None) == len(EXCHANGE_PRIORITY)

    def test_priority_matches_registry_order_today_but_is_an_independent_named_contract(self):
        """Today the ranking happens to equal `_REGISTRY`'s own array
        position (documented, not coincidental — see `EXCHANGE_PRIORITY`'s
        own module-level comment). Pinning this equality here means a
        future registry reorder that silently changes it gets caught by
        THIS test failing, not by a live collision incident."""
        assert list(EXCHANGE_PRIORITY.keys()) == list(ALL_EXCHANGES)


class TestExchangesForSegment:
    """`exchanges_for_segment()` — the source
    `scripts/generate_exchange_artifacts.py` uses to regenerate
    `backend_config.yaml`'s `market_segments.equity.exchanges` /
    `market_segments.commodity.exchanges` lists (2026-12-14 fix: those
    two lists were missing BFO/BCD from equity and NCO from commodity)."""

    def test_equity_segment_is_the_six_equity_rows_in_registry_order(self):
        from backend.shared.exchanges import exchanges_for_segment

        assert exchanges_for_segment("equity") == (
            "NSE", "BSE", "NFO", "BFO", "CDS", "BCD",
        )

    def test_commodity_segment_is_mcx_and_nco(self):
        from backend.shared.exchanges import exchanges_for_segment

        assert exchanges_for_segment("commodity") == ("MCX", "NCO")

    def test_unknown_segment_is_empty(self):
        from backend.shared.exchanges import exchanges_for_segment

        assert exchanges_for_segment("not_a_real_segment") == ()

    def test_every_code_is_classified_into_exactly_one_of_the_two_segments(self):
        from backend.shared.exchanges import exchanges_for_segment

        equity = set(exchanges_for_segment("equity"))
        commodity = set(exchanges_for_segment("commodity"))
        assert equity & commodity == set()
        assert equity | commodity == set(ALL_EXCHANGES)


class TestSegmentBucketForExchange:
    """`pnl_history.segment_bucket_for_exchange()` — the registry-derived
    replacement for the three independently hand-duplicated
    equity/derivatives/commodities dicts (`pnl_history.py`'s own
    now-removed `_DHAN_DERIVED_SEGMENT_FOR_EXCHANGE`,
    `scripts/dhan_pnl_sync.py:_SEGMENT_FOR_DHAN_EXCHANGE`,
    `scripts/kite_console_pnl_sync.py:_SEGMENT_FOR_EXCHANGE`). All three
    omitted `NCO` and silently fell back to `"equity"` — confirmed live
    bug, since NCO is a commodity exchange exactly like MCX."""

    @pytest.mark.parametrize("code,expected", [
        ("NSE", "equity"), ("BSE", "equity"),
        ("NFO", "derivatives"), ("BFO", "derivatives"),
        ("CDS", "derivatives"), ("BCD", "derivatives"),
        ("MCX", "commodities"), ("NCO", "commodities"),
    ])
    def test_every_registered_exchange(self, code, expected):
        from backend.api.algo.pnl_history import segment_bucket_for_exchange

        assert segment_bucket_for_exchange(code) == expected
        assert segment_bucket_for_exchange(code.lower()) == expected

    def test_nco_was_the_confirmed_live_bug_now_fixed(self):
        """Pins the exact regression this consolidation fixes: NCO used
        to fall through every pre-existing dict's default to 'equity'
        instead of 'commodities'."""
        from backend.api.algo.pnl_history import segment_bucket_for_exchange

        assert segment_bucket_for_exchange("NCO") == "commodities"
        assert segment_bucket_for_exchange("NCO") != "equity"

    def test_unknown_or_missing_falls_back_to_equity(self):
        from backend.api.algo.pnl_history import segment_bucket_for_exchange

        assert segment_bucket_for_exchange("WEIRD") == "equity"
        assert segment_bucket_for_exchange(None) == "equity"
        assert segment_bucket_for_exchange("") == "equity"

    def test_dhan_script_delegates_to_the_shared_helper(self):
        """`scripts/dhan_pnl_sync.py:_segment_for_exchange` must agree
        with the shared helper for every registered exchange, including
        NCO (its own dict never had an NCO entry before this fix)."""
        from scripts.dhan_pnl_sync import _segment_for_exchange
        from backend.api.algo.pnl_history import segment_bucket_for_exchange

        for code in ALL_EXCHANGES:
            assert _segment_for_exchange(code) == segment_bucket_for_exchange(code)

    def test_kite_console_script_segment_dict_derives_from_the_shared_helper(self):
        """`scripts/kite_console_pnl_sync.py:_SEGMENT_FOR_EXCHANGE` keeps
        its own narrower keyset (the exact exchanges its expiry-triggered
        sync covers — BCD/NCO deliberately excluded, see that module's
        own comment), but its VALUES must agree with the shared helper."""
        from scripts.kite_console_pnl_sync import (
            _SEGMENT_FOR_EXCHANGE,
            _EXPIRY_TRIGGER_EXCHANGES,
        )
        from backend.api.algo.pnl_history import segment_bucket_for_exchange

        assert set(_SEGMENT_FOR_EXCHANGE) == set(_EXPIRY_TRIGGER_EXCHANGES)
        for code, segment in _SEGMENT_FOR_EXCHANGE.items():
            assert segment == segment_bucket_for_exchange(code)
