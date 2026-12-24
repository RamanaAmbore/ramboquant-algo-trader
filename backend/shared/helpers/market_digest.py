"""Deterministic, non-AI "market snapshot" digest (2026-12-16).

Last resort for the public Market page when every AI provider is down.
Pure rendering only: callers (background.py) gather the inputs from the DB
and caches, so this module does no I/O, no broker calls and no AI.

By construction the digest carries NO account identifiers or portfolio
data: its inputs are index bars, the shared movers snapshot (instrument
symbols and percentages only), public news headlines and the hand-kept
macro reference values.
"""
from __future__ import annotations

import re
from datetime import date, datetime, timedelta
from typing import Any, Iterable, Optional

DIGEST_FIRST_LINE = "Auto-generated snapshot — AI summary temporarily unavailable"

# (label, value key, as_of key, unit suffix) for config `macros`.
_MACRO_ROWS = (
    ("RBI repo rate", "repo_rate_pct", "repo_rate_as_of", "%"),
    ("CPI inflation (y/y)", "cpi_yoy_pct", "cpi_as_of", "%"),
    ("IIP growth (y/y)", "iip_yoy_pct", "iip_as_of", "%"),
    ("GDP growth", "gdp_growth_pct", "gdp_as_of", "%"),
    ("USD/INR reference", "inr_usd", "inr_usd_as_of", ""),
)
_MACRO_MAX_AGE_DAYS = 180
_MAX_HEADLINES = 8
_MAX_MOVERS_EACH_SIDE = 5


def _num(v: Any) -> Optional[float]:
    try:
        f = float(v)
    except (TypeError, ValueError):
        return None
    return f if f == f and f not in (float("inf"), float("-inf")) else None


def _fmt_level(v: float) -> str:
    return f"{v:,.2f}"


def _fmt_pct(v: float) -> str:
    return f"{v:+.2f}%"


_AS_OF_RE = re.compile(r"as of (\d{4}-\d{2}-\d{2}) close")


def _as_date(v: Any) -> Optional[date]:
    if isinstance(v, datetime):
        return v.date()
    if isinstance(v, date):
        return v
    try:
        return date.fromisoformat(str(v)[:10])
    except ValueError:
        return None


def sessions_missed(as_of: date, today: date) -> int:
    """Weekdays strictly between the figures' close date and today: each is a
    session that closed with no figure in the digest (#49). Monday morning on
    Friday's close is 0. Holidays are not modelled (a holiday counts once, a
    harmless extra warning, never a missing one)."""
    n, d = 0, as_of + timedelta(days=1)
    while d < today:
        n += d.weekday() < 5
        d += timedelta(days=1)
    return n


def _oldest_index_as_of(indices: Optional[list[dict]]) -> Optional[date]:
    ds = [d for d in (_as_date(i.get("as_of")) for i in (indices or []) if _index_line(i)) if d]
    return min(ds) if ds else None


def _stale_banner(indices: Optional[list[dict]], today: date) -> list[str]:
    oldest = _oldest_index_as_of(indices)
    if oldest is None or sessions_missed(oldest, today) <= 0:
        return []
    n = sessions_missed(oldest, today)
    return [f"**STALE DATA: index figures below are from the {oldest.isoformat()} close, "
            f"{n} session{'s' if n != 1 else ''} old. Current figures are unavailable.**", ""]


def digest_figures_status(content: str, generated_by: Optional[str], today: date) -> Optional[tuple[str, int]]:
    """('stale', age_days) when a stored DIGEST's index figures are at least one
    session old at `today`, else None. Recomputed per request from the stored
    text, so a digest keeps ageing after it was written."""
    if generated_by != "digest":
        return None
    dates = [d for d in (_as_date(m) for m in _AS_OF_RE.findall(content or "")) if d]
    if not dates or sessions_missed(min(dates), today) <= 0:
        return None
    return "stale", (today - min(dates)).days


def _index_line(item: dict) -> Optional[str]:
    last = _num(item.get("last"))
    name = str(item.get("name") or "").strip()
    if last is None or not name:
        return None
    parts = [f"{name}: {_fmt_level(last)}"]
    chg = _num(item.get("change_pct"))
    if chg is not None:
        parts.append(f"({_fmt_pct(chg)})")
    as_of = item.get("as_of")
    if as_of:
        parts.append(f"as of {as_of} close")
    return "* " + " ".join(parts)


def _macro_lines(macros: Optional[dict], today: date) -> list[str]:
    out: list[str] = []
    for label, vkey, akey, unit in _MACRO_ROWS:
        val = _num((macros or {}).get(vkey))
        raw_as_of = str((macros or {}).get(akey) or "")
        if val is None or not raw_as_of:
            continue
        try:
            as_of = date.fromisoformat(raw_as_of)
        except ValueError:
            continue
        if (today - as_of).days > _MACRO_MAX_AGE_DAYS:
            continue  # never present a long-stale reference as current
        out.append(f"* {label}: {val:g}{unit} (as of {raw_as_of})")
    return out


def _mover_lines(movers: Optional[Iterable[dict]]) -> list[str]:
    rows = []
    for m in movers or []:
        pct = _num(m.get("change_pct"))
        sym = str(m.get("tradingsymbol") or "").strip()
        if pct is None or not sym:
            continue
        rows.append((sym, pct, _num(m.get("last_price"))))
    if not rows:
        return []
    rows.sort(key=lambda r: r[1], reverse=True)
    gainers = [r for r in rows if r[1] > 0][:_MAX_MOVERS_EACH_SIDE]
    losers = [r for r in reversed(rows) if r[1] < 0][:_MAX_MOVERS_EACH_SIDE]

    def _line(r) -> str:
        px = f" ₹{r[2]:,.2f}" if r[2] is not None else ""
        return f"{r[0]}{px} ({_fmt_pct(r[1])})"

    out = []
    if gainers:
        out.append("* Top gainers: " + ", ".join(_line(r) for r in gainers))
    if losers:
        out.append("* Top losers: " + ", ".join(_line(r) for r in losers))
    return out


def _headline_lines(headlines: Optional[Iterable[Any]]) -> list[str]:
    out: list[str] = []
    for h in headlines or []:
        if isinstance(h, dict):
            title, source = h.get("title"), h.get("source")
        else:
            title, source = (tuple(h) + (None,))[:2]
        title = str(title or "").strip()
        if not title:
            continue
        src = str(source or "").strip()
        out.append(f"* {title}" + (f" — {src}" if src else ""))
        if len(out) >= _MAX_HEADLINES:
            break
    return out


def render_market_digest(
    *,
    today: date,
    indices: Optional[list[dict]] = None,
    movers: Optional[list[dict]] = None,
    headlines: Optional[list[Any]] = None,
    macros: Optional[dict] = None,
) -> str:
    """Markdown digest. Every section is optional; an empty section is
    omitted, so one missing source never fails the whole digest. The first
    line is always the unavailable-AI notice."""
    lines: list[str] = [DIGEST_FIRST_LINE, ""]
    lines += _stale_banner(indices, today)

    idx = [ln for ln in (_index_line(i) for i in (indices or [])) if ln]
    if idx:
        lines += ["### Market Summary", *idx, ""]

    mv = _mover_lines(movers)
    if mv:
        lines += ["### Top Movers", *mv, ""]

    hl = _headline_lines(headlines)
    if hl:
        lines += ["### Market Events", *hl, ""]

    mc = _macro_lines(macros, today)
    if mc:
        lines += ["### Macro Snapshot", *mc, ""]

    lines.append(
        "_Disclaimer: This snapshot is compiled automatically from exchange "
        "data and public news headlines, without AI analysis. Data may be "
        "delayed. Verify from official sources (NSE, BSE, exchanges) before "
        "making investment decisions._"
    )
    return "\n".join(lines).strip()


def has_substance(*, indices=None, movers=None, headlines=None, macros=None,
                  today: Optional[date] = None) -> bool:
    """True when at least one section would render. A digest with nothing in
    it is never published (it would replace last-good content with a blank)."""
    return bool(
        [i for i in (indices or []) if _index_line(i)]
        or _mover_lines(movers)
        or _headline_lines(headlines)
        or _macro_lines(macros, today or date.today())
    )


def render_backup_data_context(
    *, indices: Optional[list[dict]] = None, headlines: Optional[list[Any]] = None,
) -> str:
    """Plain facts block handed to the backup AI provider so it narrates
    verified numbers instead of inventing them (the backup has no search
    grounding). Indices and public headlines only: no portfolio data."""
    parts: list[str] = []
    idx = [ln[2:] for ln in (_index_line(i) for i in (indices or [])) if ln]
    if idx:
        parts.append("Verified index data (use only these figures for index levels):")
        parts += [f"- {ln}" for ln in idx]
    hl = [ln[2:] for ln in _headline_lines(headlines)]
    if hl:
        parts.append("Recent headlines:")
        parts += [f"- {ln}" for ln in hl]
    return "\n".join(parts)
