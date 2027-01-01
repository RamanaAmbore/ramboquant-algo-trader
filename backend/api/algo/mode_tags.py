"""Bracket tag for a resolved execution mode, one source for logs and alerts (#38)."""
from __future__ import annotations

MODE_TAG_FOR = {
    "sim": "[SIM]", "replay": "[REPLAY]", "halt": "[HALT]",
    "shadow": "[SHADOW]", "paper": "[PAPER]", "live": "", "noop": "",
}


def mode_prefix(mode: str) -> str:
    """The tag plus a space, or nothing for live, noop and unknown modes."""
    tag = MODE_TAG_FOR.get(mode, "")
    return f"{tag} " if tag else ""
