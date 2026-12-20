"""
`backend/api/algo/derivatives.py:_instrument_index()` — 2026-12-11 fix.

Operator: "if you don't pick up exchange for commodities, mcx should
win... there should be priority if the same symbol is listed in multiple
exchanges, unless user select exchange. Check the priority and exchange
selection in order."

A follow-up audit of that explicit ask found `_instrument_index()` was
STILL a plain `{s: inst for inst in items}` dict comprehension — LAST-
write-wins over `items`' own iteration order, an implementation accident,
never a deliberate priority. It only ever "looked" correct for the one
real collision this codebase has hit (MCX vs NCO GOLD-family symbols)
because `instruments.py:_fetch_instruments()` already drops the colliding
NCO row before `items` ever reaches here — this function's own logic was
never actually fixed. These tests pin the NEW, explicit, priority-ranked
behaviour directly, independent of that upstream drop, so a future
collision on a DIFFERENT exchange pair (NFO/BFO, CDS/BCD) is also handled
correctly, not just the one pair that happened to get an upstream fix.

Five quality dimensions:
 1. SSOT   — exercises the real, shipped `_instrument_index()` and the
             real, shipped `exchange_priority_rank()` it now calls, never
             a hand-copied mirror of either.
 2. Perf   — pure, synchronous, no I/O; `conftest.py`'s
             `_reset_mcx_instrument_indexes` autouse fixture already
             clears the module-level `_INSTRUMENT_INDEX_BY_ID` cache
             between tests.
 3. Stale  — reproduces the confirmed live collision shape (MCX/NCO GOLD
             options with different real expiries) plus a hypothetical
             NFO/BFO pair to prove the fix is priority-based, not
             MCX/NCO-special-cased.
 4. Reuse  — builds `items` with the real `Instrument` struct, matching
             every other test in this suite.
 5. UX     — a wrong winner here silently corrupts expiry/lot-size/anchor
             resolution for a real held position, exactly the defect class
             this session's other fixes closed.
"""
from __future__ import annotations

from backend.api.algo.derivatives import _instrument_index
from backend.api.routes.instruments import Instrument


def _mk(s, e, **kw):
    return Instrument(s=s, e=e, t=kw.pop("t", "CE"), ls=kw.pop("ls", 1),
                       ts=kw.pop("ts", 0.5), **kw)


class TestInstrumentIndexExchangePriority:
    def test_mcx_wins_over_nco_for_a_colliding_symbol_regardless_of_array_order(self):
        """The confirmed real collision pair. Order MCX-then-NCO here —
        a plain last-write-wins dict comprehension would (coincidentally)
        get this right; the reverse-order case below proves the fix is
        priority-based, not array-order-based."""
        items = [
            _mk("GOLD26DEC125000CE", "MCX", x="2026-12-29", ls=10),
            _mk("GOLD26DEC125000CE", "NCO", x="2026-12-17", ls=1),
        ]
        idx = _instrument_index(items)
        inst = idx["GOLD26DEC125000CE"]
        assert inst.e == "MCX"
        assert inst.x == "2026-12-29"
        assert inst.ls == 10

    def test_mcx_still_wins_when_nco_is_listed_first_in_the_array(self):
        """Proves priority, not iteration order, decides the winner — the
        exact gap the pre-fix `{s: inst for inst in items}` comprehension
        had (it would have let NCO win here)."""
        items = [
            _mk("GOLD26DEC125000CE", "NCO", x="2026-12-17", ls=1),
            _mk("GOLD26DEC125000CE", "MCX", x="2026-12-29", ls=10),
        ]
        idx = _instrument_index(items)
        inst = idx["GOLD26DEC125000CE"]
        assert inst.e == "MCX"
        assert inst.x == "2026-12-29"

    def test_nfo_wins_over_bfo_for_a_hypothetical_collision_never_seen_live(self):
        """No real NFO/BFO collision has been confirmed live, but the fix
        must generalise — this is the exact scenario the pre-fix code
        would have gotten wrong if one ever occurred."""
        items = [
            _mk("NIFTY26DEC22000CE", "BFO", x="2026-12-25"),
            _mk("NIFTY26DEC22000CE", "NFO", x="2026-12-25"),
        ]
        idx = _instrument_index(items)
        assert idx["NIFTY26DEC22000CE"].e == "NFO"

    def test_cds_wins_over_bcd_for_a_hypothetical_collision(self):
        items = [
            _mk("USDINR26DECFUT", "BCD", t="FUT"),
            _mk("USDINR26DECFUT", "CDS", t="FUT"),
        ]
        idx = _instrument_index(items)
        assert idx["USDINR26DECFUT"].e == "CDS"

    def test_a_non_colliding_symbol_is_indexed_normally(self):
        items = [_mk("CRUDEOIL26JUNFUT", "MCX", t="FUT")]
        idx = _instrument_index(items)
        assert idx["CRUDEOIL26JUNFUT"].e == "MCX"

    def test_no_collision_case_unaffected(self):
        items = [
            _mk("RELIANCE", "NSE", t="EQ"),
            _mk("NIFTY26JUN22000CE", "NFO"),
        ]
        idx = _instrument_index(items)
        assert len(idx) == 2

    def test_symbol_key_is_uppercased(self):
        items = [_mk("goldm26dec125000ce", "MCX", ls=10)]
        idx = _instrument_index(items)
        assert "GOLDM26DEC125000CE" in idx

    def test_empty_items_returns_empty_dict(self):
        assert _instrument_index([]) == {}
        assert _instrument_index(None) == {}

    def test_cache_identity_still_honoured_after_the_fix(self):
        """The bounded id(items)-keyed cache this function already had must
        keep working unchanged — same list object returns the cached dict,
        not a freshly-rebuilt one."""
        items = [_mk("GOLD26DEC125000CE", "MCX", x="2026-12-29", ls=10)]
        idx1 = _instrument_index(items)
        idx2 = _instrument_index(items)
        assert idx1 is idx2
