"""Source readers for source-scan tests over modules split into facade + siblings (2026-12-21)."""
from pathlib import Path

_ALGO = Path(__file__).parent.parent / "api" / "algo"


def read_with_siblings(p: Path, prefix: str) -> str:
    return "\n".join(f.read_text(encoding="utf-8") for f in [p, *sorted(p.parent.glob(f"{prefix}_*.py"))])


def read_snapshot_sources() -> str:
    return read_with_siblings(_ALGO / "daily_snapshot.py", "daily_snapshot")


def read_quote_sources() -> str:
    return read_with_siblings(_ALGO.parent / "routes" / "quote.py", "quote")
