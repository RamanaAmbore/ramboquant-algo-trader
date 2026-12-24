"""Backup-provider hop for the market OUTLOOK (#48, 2026-12-24).

Same single backup config and fail-closed rules as the market update's
(`genai_api.build_backup_market_prompt`): the builder has NO portfolio and NO
market-report parameter (the stored market report can itself carry a
"Portfolio Highlights" section, so it is never forwarded). The outlook's
Portfolio Impact section and the portfolio / market_report blocks are
removed from the configured template; the template text (system + user,
before any data is added) is checked against the same forbidden-word guard
and the hop is skipped on any drift. Data (verified index block + public
headlines) is appended afterwards and is not guard-scanned.
"""
import re

from backend.shared.helpers import genai_api
from backend.shared.helpers.ramboq_logger import get_logger

logger = get_logger(__name__)

_DISCLAIMER_OLD = "AI-generated (Gemini) thesis with Google Search grounding"
_DISCLAIMER_NEW = "AI-generated (backup model) thesis from exchange data and news headlines"


def build_backup_outlook_prompt(now_ist: str, data_context: str,
                                headlines: "list[str] | None" = None) -> "tuple[str, str]":
    """(system_msg, user_prompt). Raises ValueError if the template, after
    stripping, still contains portfolio-related text (config drift)."""
    cfg = genai_api.ramboq_config
    user = cfg['genai_outlook_user_msg']
    user = re.sub(r'(?m)^[ \t]*5\.\s*\*Portfolio Impact\*.*\n?', '', user)
    user = re.sub(r'(?ms)^[ \t]*market_report:[ \t]*\n[ \t]*\{\{MARKET_REPORT\}\}[ \t]*\n?', '', user)
    user = re.sub(r'(?ms)^[ \t]*portfolio:[ \t]*\n[ \t]*\{\{PORTFOLIO_SYMBOLS\}\}[ \t]*\n?', '', user)
    user = user.replace(_DISCLAIMER_OLD, _DISCLAIMER_NEW)
    system = cfg['genai_outlook_system_msg']
    heads = '\n'.join(f"- {h}" for h in (headlines or [])[:50]) or "(no recent headlines)"
    user = re.sub(r'(?m)^[ \t]*recent_headlines:[ \t]*\n[ \t]*\{\{RECENT_HEADLINES\}\}[ \t]*\n?', '', user)
    tmpl = (
        f"Current date and time: {now_ist}\n\n{user}\n\n"
        "You have no web access. Use ONLY the verified data below for any "
        "index level, price or headline; never invent a number."
    )
    if genai_api._BACKUP_FORBIDDEN.search(system) or genai_api._BACKUP_FORBIDDEN.search(tmpl):
        raise ValueError("backup outlook prompt still contains portfolio-related text")
    return system, f"{tmpl}\n\n{data_context}\n\nRecent headlines:\n{heads}"


def outlook_via_backup(now_ist: str, backup_context: "str | None",
                       headlines: "list[str] | None" = None) -> "str | None":
    """Backup hop for the outlook. Needs a non-empty verified-data context."""
    if not backup_context or genai_api.backup_provider_config() is None:
        return None
    try:
        system, prompt = build_backup_outlook_prompt(now_ist, backup_context, headlines)
    except ValueError as e:
        logger.warning(f"[GENAI-BACKUP] outlook skipped: {e}")
        return None
    text = genai_api._call_backup_provider(system, prompt)
    if not text:
        return None
    logger.info("[GENAI-BACKUP] market outlook produced by backup provider")
    return genai_api._clean_genai_markdown(text)
