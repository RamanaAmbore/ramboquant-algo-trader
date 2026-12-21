"""MCP tools for the Claude-published Market summary (admin identity required).

`get_market_inputs` (read-only) returns the portfolio-free inputs and the
house-format prompt pair; `publish_market_report` (write, admin-only on the
server) posts the finished report. Neither tool sends or receives any
portfolio, holdings, positions or account text. The write tool is NOT in the
in-app research chat's allow-list (lab_chat.DENIED_TOOLS): only the external
scheduled agent publishes. No confirm-token step: an unattended agent cannot
satisfy one; the server-side admin guard + validation is the gate.
"""
from __future__ import annotations

from typing import Any, Awaitable, Callable

READ_TOOL_NAMES = ("get_market_inputs",)      # read by lab_chat.allowed_mcp_tools
TOOL_NAMES = READ_TOOL_NAMES + ("publish_market_report",)
DEFAULT_MODEL = "claude-sonnet-5-5"


def register(app: Any, get: Callable[..., Awaitable[Any]],
             post: Callable[..., Awaitable[Any]]) -> None:
    @app.tool()
    async def get_market_inputs() -> dict:
        """Portfolio-free inputs for today's Market summary: verified index
        levels, public headlines, and the system + user prompt (house format,
        section list, disclaimer). Write the report using ONLY these inputs.

        Returns:
            dict with cycle_date, now_ist, indices, headlines, data_context,
            system_prompt, user_prompt.
        """
        return await get("/api/admin/market/inputs")

    @app.tool()
    async def publish_market_report(content: str, model: str = DEFAULT_MODEL,
                                    replace: bool = False) -> dict:
        """Publish the Market summary (admin only; call once). The first line
        must be the '### ' heading of section 1 (no title or date stamp). Avoid
        the words portfolio / holding(s) / position(s): the report is
        portfolio-free and rejected otherwise.

        Args:
            content: Markdown report.
            model:   Model id, must start with 'claude-'.
            replace: Overwrite today's existing Claude report (default False).

        Returns:
            dict with status, generated_by, model, cycle_date.
        """
        return await post("/api/admin/market/publish",
                          {"content": content, "model": model, "replace": bool(replace)})
