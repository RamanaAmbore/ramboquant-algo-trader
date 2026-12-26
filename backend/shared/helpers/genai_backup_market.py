"""Backup-provider prompt for the market update (split out of genai_api, #48).

With `portfolio_text` the SAME template Gemini gets is used; without it (the external-agent
publish route) the portfolio items are stripped and a fail-closed guard applies."""
import re

from backend.shared.helpers import genai_api


def build_backup_market_prompt(now_ist: str, data_context: str,
                               portfolio_text: "str | None" = None,
                               underlyings: "list[str] | None" = None) -> "tuple[str, str]":
    """(system_msg, user_prompt) for the backup provider. With `portfolio_text` None
    (the external-agent publish route) the prompt is portfolio-free: the portfolio items
    are stripped and a fail-closed guard raises ValueError if portfolio text remains.
    With `portfolio_text` (the in-process hop) the SAME template Gemini gets is used and
    the placeholder is filled exactly as `get_market_update` does."""
    user = genai_api.ramboq_config['genai_user_msg'].replace(genai_api._BACKUP_DISCLAIMER_OLD, genai_api._BACKUP_DISCLAIMER_NEW)
    system = genai_api.ramboq_config['genai_system_msg']
    if portfolio_text is None:
        user = re.sub(r'(?m)^[ \t]*4\.\s*\*Portfolio Highlights\*.*\n?', '', user)
        user = re.sub(r'(?m)^([ \t]*)5\.(\s*\*Insights)', r'\g<1>4.\2', user)
        user = user.replace("Derivatives and Portfolio Highlights", "Derivatives")
        user = re.sub(r'(?mi)^portfolio:[ \t]*\n?\{\{PORTFOLIO_SYMBOLS\}\}[ \t]*\n?', '', user)
        user = user.replace('{{PORTFOLIO_SYMBOLS}}', '')
        forbidden = genai_api._BACKUP_FORBIDDEN
    else:
        user = user.replace('{{PORTFOLIO_SYMBOLS}}', portfolio_text)
        user += "\n\nKey underlyings to cover (include any major price movements, news, or corporate actions): " \
                + (', '.join((underlyings or [])[:50]) or 'none')
        forbidden = re.compile(r"\{\{")
    tmpl = (
        f"Current date and time: {now_ist}\n\n{user}\n\n"
        "You have no web access. Use ONLY the verified data below for any "
        "index level, price or headline; for anything not listed, describe "
        "direction in words or omit it - never invent a number.\n\n"
    )
    # Guard the template only; the public data block follows it (a headline may say "portfolio").
    if forbidden.search(system) or forbidden.search(tmpl):
        raise ValueError("backup prompt still contains unresolved or portfolio-related text")
    return system, f"{tmpl}{data_context}"
