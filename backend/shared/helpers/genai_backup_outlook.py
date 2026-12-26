"""Backup-provider hop for the market OUTLOOK (#48, 2026-12-24).

Same single backup config as the market update's
(`genai_api.build_backup_market_prompt`). Since 2026-12-26 the in-process hop sends
the SAME template Gemini gets, filled with the portfolio, the market report and the
headlines; the portfolio-free (stripped, guarded) form remains for callers that pass
no `portfolio_text`. Data (verified index block) is appended after the template.
"""
import re

from backend.shared.helpers import genai_api
from backend.shared.helpers.ramboq_logger import get_logger

logger = get_logger(__name__)

_DISCLAIMER_OLD = "AI-generated (Gemini) thesis with Google Search grounding"
_DISCLAIMER_NEW = "AI-generated (backup model) thesis from exchange data and news headlines"


def build_backup_outlook_prompt(now_ist: str, data_context: str,
                                headlines: "list[str] | None" = None,
                                portfolio_text: "str | None" = None,
                                market_content: "str | None" = None,
                                underlyings: "list[str] | None" = None) -> "tuple[str, str]":
    """(system_msg, user_prompt). With `portfolio_text` None the template is stripped of
    the portfolio / market_report items and guarded (fail closed on drift). With it, the
    SAME template Gemini gets is used and filled exactly as `get_market_outlook` does."""
    cfg = genai_api.ramboq_config
    user = cfg['genai_outlook_user_msg'].replace(_DISCLAIMER_OLD, _DISCLAIMER_NEW)
    system = cfg['genai_outlook_system_msg']
    heads = '\n'.join(f"- {h}" for h in (headlines or [])[:50]) or "(no recent headlines)"
    if portfolio_text is None:
        user = re.sub(r'(?m)^[ \t]*5\.\s*\*Portfolio Impact\*.*\n?', '', user)
        user = re.sub(r'(?ms)^[ \t]*market_report:[ \t]*\n[ \t]*\{\{MARKET_REPORT\}\}[ \t]*\n?', '', user)
        user = re.sub(r'(?ms)^[ \t]*portfolio:[ \t]*\n[ \t]*\{\{PORTFOLIO_SYMBOLS\}\}[ \t]*\n?', '', user)
        user = re.sub(r'(?m)^[ \t]*recent_headlines:[ \t]*\n[ \t]*\{\{RECENT_HEADLINES\}\}[ \t]*\n?', '', user)
        tail, forbidden = f"\n\n{data_context}\n\nRecent headlines:\n{heads}", genai_api._BACKUP_FORBIDDEN
    else:
        user = (user.replace('{{PORTFOLIO_SYMBOLS}}', portfolio_text)
                .replace('{{MARKET_REPORT}}', market_content or "(no market report available)")
                .replace('{{RECENT_HEADLINES}}', heads))
        user += ("\n\nKey underlyings currently held (consider impact on these specifically): "
                 + (', '.join((underlyings or [])[:50]) or 'none'))
        tail, forbidden = f"\n\n{data_context}", re.compile(r"\{\{")
    tmpl = (
        f"Current date and time: {now_ist}\n\n{user}\n\n"
        "You have no web access. Use ONLY the verified data below for any "
        "index level, price or headline; never invent a number."
    )
    if forbidden.search(system) or forbidden.search(tmpl):
        raise ValueError("backup outlook prompt still contains unresolved or portfolio-related text")
    return system, f"{tmpl}{tail}"


def outlook_via_backup(now_ist: str, backup_context: "str | None",
                       headlines: "list[str] | None" = None,
                       market_content: "str | None" = None) -> "str | None":
    """Backup hop for the outlook. Needs a non-empty verified-data context."""
    if not backup_context or genai_api.backup_provider_config() is None:
        return None
    try:
        portfolio_text, underlyings = genai_api._get_portfolio_details()
        system, prompt = build_backup_outlook_prompt(
            now_ist, backup_context, headlines, portfolio_text, market_content, underlyings)
    except ValueError as e:
        logger.warning(f"[GENAI-BACKUP] outlook skipped: {e}")
        return None
    text = genai_api._call_backup_provider(system, prompt)
    if not text:
        return None
    logger.info("[GENAI-BACKUP] market outlook produced by backup provider")
    return genai_api._clean_genai_markdown(text)
