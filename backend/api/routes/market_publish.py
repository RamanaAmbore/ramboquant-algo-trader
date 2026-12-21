"""Claude-published Market summary: POST /api/admin/market/publish and
GET /api/admin/market/inputs (both admin-only, prod-only).

The scheduled Claude agent (MCP tools `get_market_inputs` /
`publish_market_report`) reads portfolio-free inputs from `/inputs`, writes the
report in the house format and posts it to `/publish`. The report lands in the
same `market_report` row and dated history as the Gemini path with
generated_by='claude' and the model recorded. The portfolio-free guarantee is
the same fail-closed regex the backup AI provider uses.

Invariants: a 'claude' row of the same IST day is never overwritten without
`replace=true`; the outlook is NOT touched (it stays Gemini-only).
"""
from __future__ import annotations

import asyncio
import re
from types import SimpleNamespace
from typing import Optional

import msgspec
from litestar import Controller, get, post
from litestar.exceptions import HTTPException

from backend.api import cache as _cache_mod
from backend.api.auth_guard import admin_guard
from backend.api.schemas import MarketResponse
from backend.shared.helpers import genai_api
from backend.shared.helpers.date_time_utils import timestamp_display, timestamp_est, timestamp_indian
from backend.shared.helpers.ramboq_logger import get_logger
from backend.shared.helpers.utils import get_cycle_date, is_prod_branch

logger = get_logger(__name__)

MIN_CHARS = 300
MAX_CHARS = 20000
CLAUDE_DISCLAIMER = "AI (Claude) from exchange data and news headlines"
_HEADING = re.compile(r"^###\s+\S")
_PUBLISH_LOCK: "asyncio.Lock | None" = None


class PublishRequest(msgspec.Struct):
    content: str
    model: str
    replace: bool = False


class PublishResponse(msgspec.Struct):
    status: str
    generated_by: str
    model: str
    cycle_date: str


class MarketInputsResponse(msgspec.Struct):
    cycle_date: str
    now_ist: str
    indices: list[dict]
    headlines: list[dict]
    data_context: str
    system_prompt: str
    user_prompt: str


def validate_publish(req: PublishRequest) -> str:
    """Return the cleaned content or raise HTTPException(400) naming the rule
    (never echoing the content)."""
    model = (req.model or "").strip()
    if not model.startswith("claude-") or len(model) > 64:
        raise HTTPException(status_code=400, detail="model must start with 'claude-'")
    text = (req.content or "").strip()
    if not text:
        raise HTTPException(status_code=400, detail="content is empty")
    if len(text) < MIN_CHARS or len(text) > MAX_CHARS:
        raise HTTPException(status_code=400,
                            detail=f"content length must be {MIN_CHARS}-{MAX_CHARS} chars")
    if not _HEADING.match(text):
        raise HTTPException(
            status_code=400,
            detail="first line must be the '### ' heading of section 1 (no title or date stamp)")
    hit = genai_api._BACKUP_FORBIDDEN.search(text)
    if hit:
        raise HTTPException(
            status_code=400,
            detail=f"report must be portfolio-free; remove the term '{hit.group(0).strip()}'")
    return genai_api._clean_genai_markdown(text)


async def _inputs() -> MarketInputsResponse:
    from backend.api.background_tasks.market_content import _market_digest_inputs
    from backend.shared.helpers.market_digest import render_backup_data_context

    raw = await _market_digest_inputs()
    # Movers are deliberately NOT supplied (backup-chain parity: indices + public headlines only).
    indices = [i for i in raw.get("indices", []) if i]
    headlines = [h for h in raw.get("headlines", [])
                 if not genai_api._BACKUP_FORBIDDEN.search(str(h.get("title", "")))]
    ctx = render_backup_data_context(indices=indices, headlines=headlines)
    now_ist = (timestamp_indian().strftime("%a, %b %d, %Y, %I:%M %p IST") + " | "
               + timestamp_est().strftime("%a, %b %d, %Y, %I:%M %p %Z"))
    try:
        system, prompt = genai_api.build_backup_market_prompt(now_ist, ctx)
    except ValueError as e:
        logger.warning(f"[CLAUDE-MARKET] prompt template unusable: {e}")
        raise HTTPException(status_code=503, detail="portfolio-free prompt could not be built")
    prompt = prompt.replace(genai_api._BACKUP_DISCLAIMER_NEW, CLAUDE_DISCLAIMER)
    return MarketInputsResponse(
        cycle_date=str(get_cycle_date(hours=0, mins=0)), now_ist=now_ist, indices=indices,
        headlines=headlines, data_context=ctx, system_prompt=system, user_prompt=prompt)


async def publish_claude_market(req: PublishRequest) -> PublishResponse:
    from backend.api.background_tasks.market_content import (
        _market_row_today_info, _save_market_to_db)

    global _PUBLISH_LOCK
    if not is_prod_branch():
        raise HTTPException(status_code=403,
                            detail="Market publish is prod-only: dev serves prod's report.")
    text = validate_publish(req)
    model = req.model.strip()
    if _PUBLISH_LOCK is None:
        _PUBLISH_LOCK = asyncio.Lock()
    async with _PUBLISH_LOCK:
        today_row, by = await _market_row_today_info()
        if today_row and by == "claude" and not req.replace:
            raise HTTPException(status_code=409,
                                detail="a Claude report already exists for today; pass replace=true")
        resp = MarketResponse(content=text, cycle_date=str(get_cycle_date(hours=0, mins=0)),
                              refreshed_at=timestamp_display(), generated_by="claude")
        _cache_mod.put("market", resp, ttl_seconds=86400)   # prime, not invalidate (DB-failure safe)
        record = SimpleNamespace(content=resp.content, cycle_date=resp.cycle_date,
                                 refreshed_at=resp.refreshed_at, generated_by="claude",
                                 model=model, input_hash=None)
        if (await _save_market_to_db(record)) is False:
            _cache_mod.invalidate("market")
            raise HTTPException(status_code=500, detail="market report could not be saved")
    logger.info(f"[CLAUDE-MARKET] report published by {model} for cycle {resp.cycle_date}")
    try:
        import json
        from backend.api.routes.ws import broadcast
        broadcast(json.dumps({"event": "market_updated", "refreshed_at": timestamp_display()}))
    except Exception as e:
        logger.error(f"[CLAUDE-MARKET] WS broadcast failed: {e}")
    return PublishResponse(status="published", generated_by="claude", model=model,
                           cycle_date=resp.cycle_date)


class ClaudeMarketPublishController(Controller):
    path = "/api/admin/market"
    guards = [admin_guard]

    @get("/inputs")
    async def market_inputs(self) -> MarketInputsResponse:
        """Portfolio-free inputs + prompt pair for the Claude agent."""
        return await _inputs()

    @post("/publish")
    async def publish_market(self, data: PublishRequest) -> PublishResponse:
        """Publish the Claude-written Market summary (admin, prod only)."""
        return await publish_claude_market(data)
