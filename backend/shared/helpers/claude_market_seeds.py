"""Settings seeds for the Claude-published Market summary (data only, no imports).

Appended to `settings.SEEDS` with one line so settings.py stays under its cap.
Category "genai" is reused (the settings UI tabs on a fixed category list).
"""
from backend.shared.helpers import market_times as _mt

CLAUDE_MARKET_SEEDS: list[tuple] = [
    ("genai", "market.claude_primary_enabled", "bool", False,
     "When on, the daily Market summary is expected from the scheduled Claude "
     "agent (MCP publish_market_report). The Gemini chain is held back until "
     "market.claude_wait_until_ist and runs as the automatic backup only if "
     "no Claude report exists by then. Off = Gemini generates as before.",
     None, None),
    ("genai", "market.claude_wait_until_ist", "string", _mt.CLAUDE_WAIT_DEFAULT_STR,
     "IST HH:MM deadline for the Claude Market summary. After it, the Gemini "
     "chain (fallback model, backup provider, digest) runs. Clamped to before "
     "the 08:00 IST hard stop of the daily content cycle.",
     None, None),
]
