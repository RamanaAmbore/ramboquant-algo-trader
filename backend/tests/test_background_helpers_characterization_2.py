"""More behavioural characterization of ``backend.api.background`` helpers
(condition walkers, warm-backfill collectors, statement html, sim flag).

Every call goes through the ``backend.api.background`` facade, so these pin
behaviour independent of which split-out module holds the body.
"""
from __future__ import annotations

from datetime import date
from types import SimpleNamespace

import pandas as pd
import pytest

import backend.api.background as bg


# ── condition-tree walkers ───────────────────────────────────────────────
def test_collect_symbols_kinds_from_conditions_walks_all_any_not_and_skips_log():
    conds = [
        {"all": [
            {"scope": "symbols.price", "scope_filter": {"kind": "Pinned"}},
            {"any": [{"scope": "symbols.price", "scope_filter": {"kind": "gainers"}}]},
            {"not": {"scope": "symbols.price", "scope_filter": {"kind": "LOSERS"}}},
            {"scope": "symbols.price", "scope_filter": {"kind": "*"}},
            {"scope": "symbols.price", "scope_filter": "bogus"},
            {"scope": "positions.pnl", "scope_filter": {"kind": "watchlist"}},
            {"log": "x", "scope": "symbols.price", "scope_filter": {"kind": "ignored"}},
        ]},
        "not-a-dict",
        {"$ref": ""},
        {"$ref": "does-not-exist-fragment"},
    ]
    assert bg._collect_symbols_kinds_from_conditions(conds) == {"pinned", "gainers", "losers"}
    assert bg._collect_symbols_kinds_from_conditions([]) == set()
    assert bg._collect_symbols_kinds_from_conditions(None) == set()  # type: ignore[arg-type]


def test_conditions_reference_watchlist_scope_short_circuits_and_ignores_log():
    assert bg._conditions_reference_watchlist_scope([{"scope": "watchlist.price"}]) is True
    assert bg._conditions_reference_watchlist_scope(
        [{"any": [{"scope": "positions.pnl"}, {"not": {"scope": "watchlist.ltp"}}]}]) is True
    assert bg._conditions_reference_watchlist_scope([{"log": "x", "scope": "watchlist.price"}]) is False
    assert bg._conditions_reference_watchlist_scope([{"scope": "positions.pnl"}, 5]) is False
    assert bg._conditions_reference_watchlist_scope([{"$ref": "no-such"}]) is False
    assert bg._conditions_reference_watchlist_scope(None) is False  # type: ignore[arg-type]


# ── warm-backfill book collectors ────────────────────────────────────────
def test_bg_append_book_symbols_branches():
    symbols: list = []
    seen: set = set()
    bg._bg_append_book_symbols(pd.DataFrame(), symbols, seen, "NSE")
    bg._bg_append_book_symbols(pd.DataFrame({"x": [1]}), symbols, seen, "NSE")
    assert symbols == []
    df = pd.DataFrame({"tradingsymbol": ["abc", "ABC", "", "gold"], "exchange": ["nse", "NSE", "NSE", None]})
    bg._bg_append_book_symbols(df, symbols, seen, "MCX")
    assert symbols == [("ABC", "NSE"), ("GOLD", "MCX")]
    no_exch = pd.DataFrame({"tradingsymbol": ["def"]})
    bg._bg_append_book_symbols(no_exch, symbols, seen, "NFO")
    assert symbols[-1] == ("DEF", "NFO")


@pytest.mark.asyncio
async def test_bg_resolve_watchlist_sym_branches():
    async def mcx(sym):
        return " crudeoilm26dec " if sym == "CRUDEOIL" else None

    async def cds(sym):
        return "usdinr26dec" if sym == "USDINR" else None

    assert await bg._bg_resolve_watchlist_sym("CRUDEOIL", "MCX", mcx, cds) == "CRUDEOILM26DEC"
    assert await bg._bg_resolve_watchlist_sym("USDINR", "CDS", mcx, cds) == "USDINR26DEC"
    assert await bg._bg_resolve_watchlist_sym("UNKNOWN", "MCX", mcx, cds) == "UNKNOWN"
    assert await bg._bg_resolve_watchlist_sym("RELIANCE", "NSE", mcx, cds) == "RELIANCE"
    # a contract name (digits) is not a virtual root: returned untouched
    assert await bg._bg_resolve_watchlist_sym("CRUDEOIL26DEC", "MCX", mcx, cds) == "CRUDEOIL26DEC"


# ── sim flag, statement html ─────────────────────────────────────────────
def test_bg_is_sim_active_never_raises(monkeypatch):
    import backend.api.algo.sim.driver as drv
    monkeypatch.setattr(drv, "get_driver", lambda: SimpleNamespace(active=True))
    assert bg._bg_is_sim_active() is True
    monkeypatch.setattr(drv, "get_driver", lambda: SimpleNamespace(active=0))
    assert bg._bg_is_sim_active() is False

    def boom():
        raise RuntimeError("no driver")
    monkeypatch.setattr(drv, "get_driver", boom)
    assert bg._bg_is_sim_active() is False


def test_monthly_statement_html_colours_and_formatting():
    user = SimpleNamespace(display_name="Asha", username="asha")
    data = SimpleNamespace(
        period_start=date(2026, 11, 1), closing_share=1_250_000.0,
        share_period_delta=-50_000.0, share_period_pct=-0.0123,
        cumulative_pnl=2_500_000.0, cumulative_pnl_pct=None, share_pct=12.345,
    )
    html = bg._monthly_statement_html(user, data)
    assert "Hello Asha," in html and "Nov 2026" in html
    assert "₹12.50 L" in html and "-₹50,000" in html and "(-1.23%)" in html
    assert "#962d2d" in html and "#14653a" in html   # loss red + gain green
    assert "12.35%" in html and "(—)" in html
    # falls back to username, and a zero delta uses the neutral colour
    user2 = SimpleNamespace(display_name=None, username="bob")
    data.share_period_delta = 0
    html2 = bg._monthly_statement_html(user2, data)
    assert "Hello bob," in html2 and "#2a2418" in html2
