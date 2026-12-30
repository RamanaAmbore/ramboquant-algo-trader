"""Last completed session's settlement for a contract (#186).

The prior-settlement lookups match `daily_book.ltp` per (account, symbol). An
account that re-enters a contract after days out of it matched its own old row,
so two accounts showed different previous closes for one contract. A settlement
price belongs to the contract: when the account's own row is missing or older
than the last completed session, take that session's `daily_book.ltp` of any
account, else the settled `price_snapshot`. With neither, the old value stays
(and the caller's recency check flags it estimated).

A flat (qty=0) positions row is not an own reference: the writer stores the
exit VWAP as its `ltp`, so every query feeding this excludes it.
"""
from __future__ import annotations

from datetime import datetime

import pandas as pd
from sqlalchemy import text

from backend.api.helpers.session_bound import last_completed_session
from backend.shared.helpers.ramboq_logger import get_logger
from backend.shared.helpers.session_anchor import session_anchor, session_date_of

logger = get_logger(__name__)

_PEER_SQL = """
    SELECT DISTINCT ON (exchange, symbol) exchange, symbol, ltp AS peer_ltp, captured_at
    FROM daily_book
    WHERE kind IN ('positions', 'holdings') AND qty <> 0 AND ltp IS NOT NULL AND ltp > 0
      AND symbol = ANY(:syms)
      AND captured_at < :cutoff
    ORDER BY exchange, symbol, captured_at DESC
"""

_STORED_SQL = """
    SELECT exchange, symbol, session_date, price FROM price_snapshot
    WHERE settled AND price > 0 AND symbol = ANY(:syms) AND session_date = ANY(:days)
"""


def _outdated(refs: dict, ref_at: dict, exchange_of: dict, sessions: dict, now) -> dict:
    """key -> exchange, for keys with no reference or one from an older session.
    Fills `sessions` (exchange -> last completed session)."""
    out: dict = {}
    for key, ex in exchange_of.items():
        ex = str(ex or "").upper()
        if not ex:
            continue
        if ex not in sessions:
            sessions[ex] = last_completed_session(ex, now)
        at = ref_at.get(key)
        if key not in refs or (isinstance(at, datetime) and session_date_of(at) < sessions[ex]):
            out[key] = ex
    return out


async def _session_prices(syms: list, sessions: dict, want: dict, cutoff) -> dict:
    """(exchange, symbol) -> (price, captured_at | None) of each exchange's session."""
    from backend.api.database import async_session
    async with async_session() as s:
        book = (await s.execute(text(_PEER_SQL), {"syms": syms, "cutoff": cutoff})).all()
    found = {(e, sym): (float(v), at) for e, sym, v, at in book
             if e in sessions and isinstance(at, datetime) and session_date_of(at) >= sessions[e]}
    if all((ex, k[1]) in found for k, ex in want.items()):
        return found
    try:
        async with async_session() as s:
            stored = (await s.execute(text(_STORED_SQL), {
                "syms": syms, "days": sorted(set(sessions.values()))})).all()
        for e, sym, day, v in stored:
            if sessions.get(e) == day:
                found.setdefault((e, sym), (float(v), None))
    except Exception as exc:
        logger.warning(f"last-session price_snapshot lookup failed: {exc}")
    return found


async def use_last_session_price(refs: dict, ref_at: dict, exchange_of: dict, cutoff,
                                 *, now: "datetime | None" = None) -> None:
    """In place: `refs[(account, symbol)]` -> price, `ref_at` -> its captured_at,
    `exchange_of` -> the row's exchange. `now`/`cutoff` name the session the
    reference must precede (default: the current one). Never raises."""
    try:
        sessions: dict = {}
        want = _outdated(refs, ref_at, exchange_of, sessions, now)
        if not want:
            return
        found = await _session_prices(sorted({k[1] for k in want}), sessions, want, cutoff)
        for key, ex in want.items():
            hit = found.get((ex, key[1]))
            if not hit:
                continue
            refs[key] = hit[0]
            if hit[1] is None:
                ref_at.pop(key, None)
            else:
                ref_at[key] = hit[1]
    except Exception as exc:
        logger.warning(f"last-session settlement lookup failed: {exc}")


async def use_for_frame(refs: dict, ref_at: dict, raw: pd.DataFrame, cutoff) -> None:
    """`use_last_session_price` for every row of a live frame."""
    if 'exchange' not in raw.columns:
        return
    await use_last_session_price(refs, ref_at, {
        (str(a), str(t)): e for a, t, e in
        zip(raw['account'], raw['tradingsymbol'], raw['exchange'])}, cutoff)


async def apply_to_frame(raw: pd.DataFrame, own: dict, cutoff) -> list:
    """Correct `prev_close` of a live frame whose own-account reference (`own`:
    (account, symbol) -> value) is missing or outdated. Returns changed indices."""
    if 'exchange' not in raw.columns:
        return []
    keys = {i: (str(a), str(t)) for i, a, t in
            zip(raw.index, raw['account'], raw['tradingsymbol'])}
    refs = dict(own)
    ref_at = raw.attrs.setdefault("_snapshot_ref_at", {})
    await use_last_session_price(refs, ref_at, dict(zip(keys.values(), raw['exchange'])), cutoff)
    current = pd.to_numeric(raw['prev_close'], errors='coerce').fillna(0)
    changed = [i for i, k in keys.items()
               if k in refs and refs[k] != own.get(k) and abs(refs[k] - current[i]) > 0.005]
    for i in changed:
        raw.at[i, 'prev_close'] = refs[keys[i]]
    return changed


async def bound_snapshot_rows(rows: list, *, settle: int, settle_at: int,
                              captured: int = 9) -> list:
    """Closed-hours batch rows (account, symbol, exchange, ...): replace column
    `settle` when it is not from the last session before the row's own batch."""
    batches: dict = {}
    for r in rows:
        if len(r) > settle and isinstance(r[captured], datetime):
            batches.setdefault(session_anchor(r[captured]), []).append(r)
    found: dict = {}
    for anchor, group in batches.items():
        refs = {(r[0], r[1]): float(r[settle]) for r in group if r[settle] is not None}
        ref_at = {(r[0], r[1]): r[settle_at] for r in group
                  if len(r) > settle_at and r[settle_at] is not None}
        await use_last_session_price(refs, ref_at, {(r[0], r[1]): r[2] for r in group},
                                     anchor, now=anchor)
        found.update({(anchor, k): v for k, v in refs.items()})
    out = []
    for r in rows:
        key = ((session_anchor(r[captured]), (r[0], r[1]))
               if len(r) > settle and isinstance(r[captured], datetime) else None)
        if key in found and found[key] != r[settle]:
            r = (*r[:settle], found[key], *r[settle + 1:])
        out.append(r)
    return out
