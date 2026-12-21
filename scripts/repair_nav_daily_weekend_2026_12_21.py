"""Repair `nav_daily` rows written UNDERSTATED on non-trading days.

Defect (2026-12-21): the 16:00-IST weekend fallback of the NAV cron forced
an understated row (cash_total=0, funds leg missing) for Sat 2026-12-19 and
Sun 2026-12-20. This script replaces every such row with a carry-forward of
the most recent good earlier row.

Safety:
  * DRY-RUN by default; nothing is written without --apply.
  * Touches ONLY rows whose note LIKE 'errors: UNDERSTATED%' AND whose
    as_of_date is a NON-trading day (weekend, or listed via --holiday).
    A trading-day understated row is reported and never modified.
  * Idempotent: a repaired row's note no longer matches, so re-runs are no-ops.
  * Account ids in output are masked.

Usage (operator decides; run from the checkout whose DB you mean):
  venv/bin/python scripts/repair_nav_daily_weekend_2026_12_21.py            # dry run
  venv/bin/python scripts/repair_nav_daily_weekend_2026_12_21.py --apply
  ... --holiday 2026-11-09   # extra non-trading weekday (repeatable)
"""
from __future__ import annotations

import argparse
import asyncio
import sys
from datetime import date
from pathlib import Path
from typing import Callable, Optional

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

BAD_NOTE_PREFIX = "errors: UNDERSTATED"


def is_bad_note(note: Optional[str]) -> bool:
    return bool(note) and note.startswith(BAD_NOTE_PREFIX)


def is_tainted(note: Optional[str]) -> bool:
    """A row that must never be used as a carry-forward source."""
    return bool(note) and ("UNDERSTATED" in note or "FORCED" in note)


def weekend_or_listed(holidays: set) -> Callable[[date], bool]:
    return lambda d: d.weekday() >= 5 or d in holidays


def plan_repairs(rows: list, non_trading: Callable[[date], bool]) -> list:
    """Pure selection logic. `rows`: dicts with as_of_date, nav, cash_total,
    positions_mtm, holdings_mtm, accounts_snapshot, note.

    Returns [{"target": row, "source": row | None, "skip": reason | None}]
    for every row matching the bad-note prefix, ascending by date.
    """
    ordered = sorted(rows, key=lambda r: r["as_of_date"])
    out = []
    good: list = []  # ascending list of usable sources (incl. repaired targets)
    for r in ordered:
        if not is_bad_note(r["note"]):
            if not is_tainted(r["note"]):
                good.append(r)
            continue
        entry = {"target": r, "source": None, "skip": None}
        if not non_trading(r["as_of_date"]):
            entry["skip"] = "trading day - not touched"
        else:
            prior = [g for g in good if g["as_of_date"] < r["as_of_date"]]
            if not prior:
                entry["skip"] = "no good earlier row to carry forward"
            else:
                entry["source"] = prior[-1]
                good.append({**prior[-1], "as_of_date": r["as_of_date"]})
        out.append(entry)
    return out


def carry_note(source: dict, old_note: str) -> str:
    return (f"carry-forward of {source['as_of_date'].isoformat()} NAV "
            f"(non-trading day; repaired from understated row: "
            f"{(old_note or '')[:150]})")


def _mask(text: str) -> str:
    try:
        from backend.shared.helpers.utils import mask_account_in_text
        return mask_account_in_text(text) or ""
    except Exception:
        return text


def _fmt(r: dict) -> str:
    return (f"nav={float(r['nav']):,.0f} cash={float(r['cash_total']):,.0f} "
            f"pos={float(r['positions_mtm']):,.0f} "
            f"hold={float(r['holdings_mtm']):,.0f}")


async def main(apply: bool, holidays: set) -> int:
    from sqlalchemy import select, update
    from backend.api.database import async_session
    from backend.api.models import NavDaily

    async with async_session() as s:
        res = (await s.execute(select(NavDaily).order_by(NavDaily.as_of_date))).scalars().all()
        rows = [dict(
            as_of_date=m.as_of_date, nav=m.nav, cash_total=m.cash_total,
            positions_mtm=m.positions_mtm, holdings_mtm=m.holdings_mtm,
            accounts_snapshot=m.accounts_snapshot, note=m.note,
        ) for m in res]
        plan = plan_repairs(rows, weekend_or_listed(holidays))
        print(f"mode={'APPLY' if apply else 'DRY-RUN'}  candidates={len(plan)}")
        done = 0
        for e in plan:
            t, src = e["target"], e["source"]
            print(f"- {t['as_of_date']} ({t['as_of_date']:%a}) BEFORE {_fmt(t)}")
            print(f"    note: {_mask(t['note'])[:160]}")
            if src is None:
                print(f"    SKIP: {e['skip']}")
                continue
            print(f"    AFTER  {_fmt(src)}  (from {src['as_of_date']})")
            if apply:
                await s.execute(
                    update(NavDaily)
                    .where(NavDaily.as_of_date == t["as_of_date"],
                           NavDaily.note.like(BAD_NOTE_PREFIX + "%"))
                    .values(
                        nav=src["nav"], cash_total=src["cash_total"],
                        positions_mtm=src["positions_mtm"],
                        holdings_mtm=src["holdings_mtm"],
                        accounts_snapshot=src["accounts_snapshot"] or [],
                        note=carry_note(src, t["note"]),
                    )
                )
                done += 1
        if apply:
            await s.commit()
        print(f"{'repaired' if apply else 'would repair'}: "
              f"{done if apply else sum(1 for e in plan if e['source'])} row(s)")
    return 0


if __name__ == "__main__":
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--apply", action="store_true", help="write changes (default: dry run)")
    ap.add_argument("--holiday", action="append", default=[], help="extra non-trading YYYY-MM-DD")
    a = ap.parse_args()
    hs = {date.fromisoformat(x) for x in a.holiday}
    sys.exit(asyncio.run(main(a.apply, hs)))
