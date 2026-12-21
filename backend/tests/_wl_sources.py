"""Source reader for watchlist source-scan tests: the facade plus the
modules extracted from it (watchlist split 2026-12-21)."""
from pathlib import Path

_ROUTES = Path(__file__).parent.parent / "api" / "routes"
_WL_SOURCES = [
    "watchlist.py", "watchlist_schemas.py", "watchlist_items.py",
    "watchlist_quotes.py", "watchlist_movers_calc.py",
]


def read_watchlist_sources() -> str:
    return "\n\n".join((_ROUTES / n).read_text(encoding="utf-8") for n in _WL_SOURCES)
