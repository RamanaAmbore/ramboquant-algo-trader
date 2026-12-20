"""Paper-row chase helper split out of orders.py (pure no-behaviour extraction)."""

from __future__ import annotations


def _chase_process_paper_row(r, _paper_open_ids: set, dry_run: bool = False) -> tuple[bool, int]:
    """Handle one paper-mode row. Returns `(drop, dropped_paper_delta)`.
    Only counts as `dropped_paper` when this call actually flipped the
    row from OPEN → UNFILLED (concurrent step() may have raced us to a
    terminal state — do NOT overcount those).

    `dry_run=True` computes the SAME decision without mutating `r` —
    used by `list_active_chases`'s unlocked classification pass so it
    can determine which rows need a row lock without writing to any
    row that hasn't been locked yet.
    """
    if r.id in _paper_open_ids:
        return False, 0
    if r.status == "OPEN":
        if not dry_run:
            r.status = "UNFILLED"
            r.detail = ((r.detail or "")[:200]
                        + " · paper engine no longer tracking")
        return True, 1
    return True, 0
