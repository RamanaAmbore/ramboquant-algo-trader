"""Preflight margin: MCX falls back to the equity wallet when the commodity wallet is disabled."""
from backend.tests.bg_source import BG_SOURCE
import asyncio
from pathlib import Path

import pytest

from backend.api.algo import actions_preflight as pf

_ROOT = Path(__file__).resolve().parents[2]


class _Broker:
    def __init__(self, payload):
        self._payload = payload

    def margins(self, segment=None):
        return self._payload


@pytest.mark.asyncio
async def test_commodity_disabled_falls_back_to_equity_wallet():
    payload = {
        "equity": {"enabled": True, "net": 4_396_449.9},
        "commodity": {"enabled": False, "net": 0},
    }
    m, err = await pf._preflight_fetch_account_margins(_Broker(payload), asyncio.get_running_loop(), "commodity")
    assert err is None
    assert m["_wallet"] == "equity"
    enabled, available = pf._preflight_resolve_available_margin((m, None), "commodity", "ZG0790")
    assert enabled is True
    assert available == 4_396_449.9


@pytest.mark.asyncio
async def test_enabled_commodity_wallet_is_used_as_is():
    payload = {
        "equity": {"enabled": True, "net": 4_000_000},
        "commodity": {"enabled": True, "net": 250_000},
    }
    m, _ = await pf._preflight_fetch_account_margins(_Broker(payload), asyncio.get_running_loop(), "commodity")
    assert m["_wallet"] == "commodity"
    assert pf._preflight_resolve_available_margin((m, None), "commodity", "ZG0790") == (True, 250_000.0)


@pytest.mark.asyncio
async def test_both_wallets_disabled_stays_disabled():
    payload = {
        "equity": {"enabled": False, "net": 0},
        "commodity": {"enabled": False, "net": 0},
    }
    m, _ = await pf._preflight_fetch_account_margins(_Broker(payload), asyncio.get_running_loop(), "commodity")
    enabled, _ = pf._preflight_resolve_available_margin((m, None), "commodity", "ZG0790")
    assert enabled is False


def test_take_profit_price_is_tick_aligned_in_source():
    src = (_ROOT / "backend/api/routes/orders_place.py").read_text(encoding="utf-8")
    assert "_align_price_to_tick(parent.exchange, parent.symbol, tp_price)" in src
    assert "round(tp_price, 2)" not in src


def test_broker_issue_upsert_uses_cast_not_double_colon():
    src = BG_SOURCE.read_text(encoding="utf-8")
    assert "CAST(:breakdown AS jsonb)" in src
    assert ":breakdown::jsonb" not in src


def test_ntfy_startup_log_does_not_include_topic():
    src = (_ROOT / "backend/api/algo/agent_engine.py").read_text(encoding="utf-8")
    assert "ntfy configured (topic=" not in src


# ---------------------------------------------------------------------------
# 2026-12-14 — `_EXCHANGE_SEGMENT` consolidated onto the canonical
# `backend.shared.exchanges.segment_for_exchange()` registry.
#
# Behaviour change, confirmed correct: the OLD local dict mapped CDS/BCD
# to a "currency" wallet that Kite's real margins API does not have (every
# OTHER `broker.margins(segment=...)` call site in this codebase only ever
# uses "equity"/"commodity" — see daily_snapshot.py's `for seg_key in
# ("equity", "commodity")` and background.py's identical loop). CDS/BCD
# currency-derivatives margin actually lives in the EQUITY wallet, matching
# the registry's own classification for both.
# ---------------------------------------------------------------------------

class TestPreflightMarginSegmentConsolidation:
    @pytest.mark.parametrize("exchange, expected", [
        ("NSE", "equity"),
        ("BSE", "equity"),
        ("NFO", "equity"),
        ("BFO", "equity"),
        # The real fix: CDS/BCD resolve to "equity" (the only wallet Kite's
        # margins API actually exposes for currency derivatives), never
        # the OLD, bogus "currency" value.
        ("CDS", "equity"),
        ("BCD", "equity"),
        ("MCX", "commodity"),
        ("NCO", "commodity"),
    ])
    def test_every_registered_exchange_matches_the_registry(self, exchange, expected):
        assert pf._preflight_margin_segment(exchange) == expected

    def test_unknown_exchange_fails_safe_to_equity(self):
        """Mirrors the OLD dict's own `.get(exchange, "equity")` default
        for an exchange the registry itself doesn't recognise."""
        assert pf._preflight_margin_segment("ZZZ") == "equity"
        assert pf._preflight_margin_segment("") == "equity"

    def test_old_exchange_segment_dict_is_gone(self):
        """The old hand-maintained dict declaration must not quietly
        resurface as a second, independent copy (the name may still
        appear in this module's own explanatory docstring/comments)."""
        src = (_ROOT / "backend/api/algo/actions_preflight.py").read_text(encoding="utf-8")
        assert "_EXCHANGE_SEGMENT: dict[str, str] = {" not in src
        assert not hasattr(pf, "_EXCHANGE_SEGMENT")

    @pytest.mark.asyncio
    async def test_cds_account_margins_now_queries_the_equity_wallet(self):
        """End-to-end through `_preflight_fetch_account_margins` --
        confirms a CDS preflight call now actually queries Kite's real
        "equity" wallet (where CDS margin genuinely lives), not the bogus
        "currency" key Kite's API doesn't expose."""
        payload = {
            "equity": {"enabled": True, "net": 500_000},
            "commodity": {"enabled": True, "net": 100_000},
        }
        segment = pf._preflight_margin_segment("CDS")
        assert segment == "equity"
        m, err = await pf._preflight_fetch_account_margins(
            _Broker(payload), asyncio.get_running_loop(), segment,
        )
        assert err is None
        assert m["_wallet"] == "equity"
        assert m["net"] == 500_000
