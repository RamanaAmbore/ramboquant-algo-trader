"""Source access for tests that grep the background-task code.

``backend/api/background.py`` used to be one ~12k-line file; its task bodies now
live in ``backend/api/background_tasks/*.py`` and ``background.py`` is a facade.
Source-text assertions ("function X exists", "body of Y contains Z", "no leftover
W") must therefore read the whole family. ``BG_SOURCE`` is a ``Path``-like object
whose ``read_text()`` returns the facade plus every module, each separated by a
``# ==== <file> ====`` line (a non-indented line, so regex extractions that stop at
the next top-level statement never spill into the next module's header).
"""
from __future__ import annotations

from pathlib import Path

API_DIR = Path(__file__).resolve().parent.parent / "api"
FACADE = API_DIR / "background.py"
TASKS_DIR = API_DIR / "background_tasks"


def bg_files() -> list[Path]:
    return [FACADE, *sorted(TASKS_DIR.glob("*.py"))]


def bg_source() -> str:
    parts = []
    for p in bg_files():
        parts.append(f"\n\n# ==== {p.relative_to(API_DIR.parent.parent)} ====\n")
        parts.append(p.read_text(encoding="utf-8"))
    return "".join(parts)


def bg_module_source(module: str) -> str:
    """Source of one split-out module, e.g. ``bg_module_source("post_market")``."""
    return (TASKS_DIR / f"{module}.py").read_text(encoding="utf-8")


class _BgSourcePath:
    """Drop-in for ``Path(".../background.py")`` in source-grep tests."""

    name = "background.py"

    def read_text(self, *args, **kwargs) -> str:
        return bg_source()

    def exists(self) -> bool:
        return FACADE.exists()

    def __str__(self) -> str:
        return str(FACADE)


BG_SOURCE = _BgSourcePath()
