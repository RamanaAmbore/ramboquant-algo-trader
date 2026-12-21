"""Claude-published Market summary: route validation/replace rules, MCP tools,
cycle gating (fake clock, no real sleeping), 'claude' status handling, and the
portfolio-free guard."""
from __future__ import annotations

from datetime import datetime
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from litestar.exceptions import HTTPException

pytestmark = [pytest.mark.asyncio, pytest.mark.filterwarnings("ignore::pytest.PytestWarning")]

GOOD = "### Market Summary\n" + ("Nifty closed higher on broad buying. " * 12) + \
    "\n\n### Insights & Outlook\nWatch crude and the dollar."


def _req(**kw):
    from backend.api.routes.market_publish import PublishRequest
    d = dict(content=GOOD, model="claude-sonnet-5-5", replace=False)
    d.update(kw)
    return PublishRequest(**d)


# ---------------------------------------------------------------- validation
@pytest.mark.parametrize("kw,frag", [
    (dict(model="gemini-3"), "claude-"),
    (dict(content="   "), "empty"),
    (dict(content="### x"), "length"),
    (dict(content="### a\n" + "x" * 30000), "length"),
    (dict(content="Market Report - Mon\n" + "x" * 400), "heading"),
    (dict(content="### Summary\n" + "word " * 100 + "your portfolio gained"), "portfolio"),
    (dict(content="### Summary\n" + "word " * 100 + "FIIs cut short positions"), "position"),
])
async def test_validate_rejects(kw, frag):
    from backend.api.routes.market_publish import validate_publish
    with pytest.raises(HTTPException) as e:
        validate_publish(_req(**kw))
    assert e.value.status_code == 400 and frag in e.value.detail
    assert "word word" not in e.value.detail          # never echoes content


async def test_validate_accepts_and_strips_emphasis():
    from backend.api.routes.market_publish import validate_publish
    out = validate_publish(_req(content=GOOD.replace("Nifty", "**Nifty**")))
    assert out.startswith("### Market Summary") and "**" not in out


# ------------------------------------------------------------------- publish
@pytest.fixture
def pub(monkeypatch):
    import backend.api.routes.market_publish as mp
    import backend.api.background_tasks.market_content as mc
    from backend.api import cache
    saved = []
    state = {"row": (False, None)}
    monkeypatch.setattr(mp, "is_prod_branch", lambda: True)
    monkeypatch.setattr(mc, "_market_row_today_info", AsyncMock(side_effect=lambda: state["row"]))

    async def save(rec):
        saved.append(rec)
        return True
    monkeypatch.setattr(mc, "_save_market_to_db", save)
    mp._PUBLISH_LOCK = None
    cache.invalidate("market")
    return SimpleNamespace(mp=mp, saved=saved, state=state, cache=cache)


async def test_publish_saves_primes_cache_and_records_model(pub):
    out = await pub.mp.publish_claude_market(_req())
    assert (out.status, out.generated_by, out.model) == ("published", "claude", "claude-sonnet-5-5")
    rec = pub.saved[0]
    assert rec.generated_by == "claude" and rec.model == "claude-sonnet-5-5"
    assert rec.cycle_date == out.cycle_date and rec.content.startswith("### ")
    cached = await pub.cache.get_or_fetch("market", AsyncMock(side_effect=AssertionError), 60)
    assert cached.generated_by == "claude"


@pytest.mark.parametrize("by", ["ai", "digest", None])
async def test_publish_replaces_same_day_gemini_or_digest(pub, by):
    pub.state["row"] = (True, by)
    assert (await pub.mp.publish_claude_market(_req())).generated_by == "claude"


async def test_publish_never_overwrites_claude_without_replace(pub):
    pub.state["row"] = (True, "claude")
    with pytest.raises(HTTPException) as e:
        await pub.mp.publish_claude_market(_req())
    assert e.value.status_code == 409 and not pub.saved
    assert (await pub.mp.publish_claude_market(_req(replace=True))).status == "published"
    assert len(pub.saved) == 1


async def test_publish_yesterdays_claude_row_is_replaceable(pub):
    pub.state["row"] = (False, "claude")
    assert (await pub.mp.publish_claude_market(_req())).status == "published"


async def test_publish_prod_only_and_save_failure(pub, monkeypatch):
    import backend.api.background_tasks.market_content as mc
    monkeypatch.setattr(pub.mp, "is_prod_branch", lambda: False)
    with pytest.raises(HTTPException) as e:
        await pub.mp.publish_claude_market(_req())
    assert e.value.status_code == 403
    monkeypatch.setattr(pub.mp, "is_prod_branch", lambda: True)
    monkeypatch.setattr(mc, "_save_market_to_db", AsyncMock(return_value=False))
    with pytest.raises(HTTPException) as e:
        await pub.mp.publish_claude_market(_req())
    assert e.value.status_code == 500


async def test_controllers_are_admin_guarded():
    from backend.api.auth_guard import admin_guard
    import backend.api.routes.market_publish as mp
    assert admin_guard in mp.ClaudeMarketPublishController.guards
    assert mp.ClaudeMarketPublishController.path == "/api/admin/market"


async def test_inputs_are_portfolio_free(monkeypatch):
    import backend.api.background_tasks.market_content as mc
    import backend.api.routes.market_publish as mp
    from backend.shared.helpers import genai_api
    monkeypatch.setattr(mc, "_market_digest_inputs", AsyncMock(return_value={
        "indices": [{"name": "NIFTY 50", "last": 24000.0, "change_pct": 0.5, "as_of": "2026-12-19"}],
        "movers": [{"tradingsymbol": "MYHOLDING", "change_pct": 9}],
        "headlines": [{"title": "RBI holds rates", "source": "x"},
                      {"title": "Fund trims holdings in IT", "source": "y"}],
        "macros": {}}))
    out = await mp._inputs()
    blob = " ".join([out.data_context, out.system_prompt, out.user_prompt])
    assert not genai_api._BACKUP_FORBIDDEN.search(blob)
    assert "MYHOLDING" not in blob and "holdings" not in blob.lower()
    assert "RBI holds rates" in out.data_context
    assert "AI (Claude)" in out.user_prompt and "Gemini" not in out.user_prompt


# ----------------------------------------------------------------------- MCP
class _App:
    def __init__(self):
        self.tools = {}

    def tool(self):
        def deco(fn):
            self.tools[fn.__name__] = fn
            return fn
        return deco


async def test_mcp_tools_call_routes_and_register():
    from backend.mcp.claude_market_tools import register, TOOL_NAMES
    calls = []

    async def g(path, params=None):
        calls.append(("GET", path))
        return {"ok": 1}

    async def p(path, body):
        calls.append(("POST", path, body))
        return {"status": "published"}
    app = _App()
    register(app, g, p)
    assert set(app.tools) == set(TOOL_NAMES)
    await app.tools["get_market_inputs"]()
    await app.tools["publish_market_report"]("c", replace=True)
    assert calls[0] == ("GET", "/api/admin/market/inputs")
    assert calls[1] == ("POST", "/api/admin/market/publish",
                        {"content": "c", "model": "claude-sonnet-5-5", "replace": True})


async def test_mcp_registered_and_write_tool_not_in_chat_allowlist():
    import backend.mcp.kite_server as ks
    from backend.api.algo import lab_chat
    lab_chat.allowed_mcp_tools.cache_clear()
    names = [t.name for t in ks.app._tool_manager.list_tools()]
    assert "get_market_inputs" in names and "publish_market_report" in names
    allowed = lab_chat.allowed_mcp_tools()
    assert any(n.endswith("get_market_inputs") for n in allowed)
    assert not any(n.endswith("publish_market_report") for n in allowed)
    assert "publish_market_report" in lab_chat.DENIED_TOOLS


async def test_mcp_and_route_payloads_have_no_portfolio_fields():
    import msgspec
    from backend.api.routes.market_publish import MarketInputsResponse, PublishRequest, PublishResponse
    fields = set()
    for cls in (MarketInputsResponse, PublishRequest, PublishResponse):
        fields |= {f.name for f in msgspec.structs.fields(cls)}
    assert not any(w in f for f in fields for w in ("portfolio", "holding", "position", "account"))


# ------------------------------------------------------------ status/history
async def test_claude_status_treated_like_ai():
    from backend.api.routes.market import compute_market_status
    from backend.api.schemas import MarketResponse
    now = datetime(2026, 12, 21, 10, 0)
    import pytz  # noqa: F401
    r = MarketResponse(content="### x", cycle_date="2026-12-21", refreshed_at="t", generated_by="claude")
    out = compute_market_status(r, now=now)
    assert (out.status, out.age_days, out.generated_by) == ("ok", 0, "claude")
    from backend.shared.helpers.settings import SEEDS
    keys = {s[1] for s in SEEDS}
    assert {"market.claude_primary_enabled", "market.claude_wait_until_ist"} <= keys


async def test_history_claude_replaces_ai_and_digest_never_replaces_claude():
    from sqlalchemy import select
    from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine
    import backend.api.models_market_history as m
    from backend.api.database import Base
    from backend.api.helpers.market_history import write_market_history as w
    eng = create_async_engine("sqlite+aiosqlite:///:memory:")
    async with eng.begin() as c:
        await c.run_sync(lambda sc: Base.metadata.create_all(sc, tables=[m.MarketReportHistory.__table__]))
    fac = async_sessionmaker(eng, class_=AsyncSession, expire_on_commit=False)
    mk = lambda c, by, model=None: SimpleNamespace(content=c, cycle_date="2026-12-21", generated_by=by, model=model)  # noqa: E731
    await w("report", mk("g", "ai"), fac)
    await w("report", mk("c", "claude", "claude-sonnet-5-5"), fac)
    await w("report", mk("d", "digest"), fac)
    async with fac() as s:
        rows = (await s.execute(select(m.MarketReportHistory))).scalars().all()
    assert len(rows) == 1 and rows[0].content == "c" and rows[0].generated_by == "claude"
    assert rows[0].model == "claude-sonnet-5-5"
    await eng.dispose()


# -------------------------------------------------------------------- gating
def _settings(monkeypatch, enabled, until="06:45"):
    import backend.api.background_tasks.claude_market as cm
    monkeypatch.setattr(cm, "get_bool", lambda k, d=False: enabled)
    monkeypatch.setattr(cm, "get_string", lambda k, d="": until)
    return cm


def _row(monkeypatch, value):
    import backend.api.background_tasks.market_content as mc
    monkeypatch.setattr(mc, "_market_row_today_info", AsyncMock(side_effect=lambda: value()))


@pytest.mark.parametrize("raw,exp", [("06:45", (6, 45)), ("junk", (6, 45)), ("25:00", (6, 45)),
                                      ("09:30", (7, 59)), ("08:00", (7, 59)), ("5:05", (5, 5))])
async def test_deadline_parse_and_clamp(monkeypatch, raw, exp):
    assert _settings(monkeypatch, True, raw).deadline_hm() == exp


async def test_gate_inactive_when_disabled_or_claude_row_or_after_deadline(monkeypatch):
    t = lambda h, m: datetime(2026, 12, 21, h, m)  # noqa: E731
    cm = _settings(monkeypatch, False)
    _row(monkeypatch, lambda: (False, None))
    assert not await cm.claude_gate_active(now=t(5, 40))
    cm = _settings(monkeypatch, True)
    assert await cm.claude_gate_active(now=t(5, 40))
    assert not await cm.claude_gate_active(now=t(6, 45))        # deadline passed
    assert not await cm.claude_gate_active(True, now=t(5, 40))  # quota-blocked Gemini day
    _row(monkeypatch, lambda: (True, "claude"))
    assert not await cm.claude_gate_active(now=t(5, 40))
    _row(monkeypatch, lambda: (True, "ai"))                     # Gemini row today: wait is moot too
    assert await cm.claude_gate_active(now=t(5, 40))


async def test_market_step_skips_gemini_while_gate_active(monkeypatch):
    import backend.api.background_tasks.market_content as mc
    _settings(monkeypatch, True)
    _row(monkeypatch, lambda: (False, None))
    monkeypatch.setattr(mc, "_market_needs_refresh_today", AsyncMock(return_value=True))
    monkeypatch.setattr(mc, "timestamp_indian", lambda: datetime(2026, 12, 21, 5, 40))
    monkeypatch.setattr("backend.api.background_tasks.claude_market.timestamp_indian",
                        lambda: datetime(2026, 12, 21, 5, 40))
    gem, quota, digest = AsyncMock(return_value=True), AsyncMock(), AsyncMock()
    monkeypatch.setattr(mc, "_perform_market_refresh_once", gem)
    monkeypatch.setattr(mc, "_daily_content_note_quota_failure", quota)
    monkeypatch.setattr(mc, "_publish_market_digest", digest)
    assert await mc._dc_market_step(False) == (False, False)
    gem.assert_not_called(); quota.assert_not_called(); digest.assert_not_called()   # noqa: E702


async def test_market_step_claude_row_today_is_done_without_gemini(monkeypatch):
    import backend.api.background_tasks.market_content as mc
    _settings(monkeypatch, True)
    monkeypatch.setattr(mc, "_market_needs_refresh_today", AsyncMock(return_value=False))
    gem = AsyncMock(return_value=True)
    monkeypatch.setattr(mc, "_perform_market_refresh_once", gem)
    assert await mc._dc_market_step(False) == (True, False)
    gem.assert_not_called()


@pytest.mark.parametrize("enabled,late", [(False, False), (True, True)])
async def test_market_step_runs_gemini_chain_when_flag_off_or_after_deadline(monkeypatch, enabled, late):
    import backend.api.background_tasks.market_content as mc
    _settings(monkeypatch, enabled)
    _row(monkeypatch, lambda: (False, None))
    now = datetime(2026, 12, 21, 7 if late else 5, 0)
    monkeypatch.setattr("backend.api.background_tasks.claude_market.timestamp_indian", lambda: now)
    monkeypatch.setattr(mc, "timestamp_indian", lambda: now)
    monkeypatch.setattr(mc, "_market_needs_refresh_today", AsyncMock(return_value=True))
    gem = AsyncMock(return_value=True)
    monkeypatch.setattr(mc, "_perform_market_refresh_once", gem)
    assert await mc._dc_market_step(False) == (True, False)
    gem.assert_awaited_once()


async def test_gate_sleep_flag_off_is_one_full_sleep(monkeypatch):
    cm = _settings(monkeypatch, False)
    slept = []

    async def sl(s):
        slept.append(s)
    await cm.gate_sleep(False, sleep_fn=sl, now_fn=lambda: datetime(2026, 12, 21, 5, 40))
    assert slept == [1800]


async def test_gate_sleep_returns_when_claude_row_appears(monkeypatch):
    cm = _settings(monkeypatch, True)
    clock = {"n": 0}
    slept = []

    async def sl(s):
        slept.append(s)
        clock["n"] += 1
    _row(monkeypatch, lambda: (clock["n"] >= 3, "claude" if clock["n"] >= 3 else None))
    await cm.gate_sleep(False, sleep_fn=sl, now_fn=lambda: datetime(2026, 12, 21, 5, 40))
    assert slept == [60, 60, 60]


async def test_gate_sleep_stops_at_deadline_and_cap(monkeypatch):
    cm = _settings(monkeypatch, True)
    _row(monkeypatch, lambda: (False, None))
    now = {"t": datetime(2026, 12, 21, 6, 43)}
    slept = []

    async def sl(s):
        slept.append(s)
        now["t"] = now["t"].replace(minute=now["t"].minute + 1)
    await cm.gate_sleep(False, sleep_fn=sl, now_fn=lambda: now["t"])
    assert slept == [60, 60]                                     # 06:45 reached -> gate inactive
    # hard cap: never longer than full_seconds even if the deadline is far
    slept.clear()
    now["t"] = datetime(2026, 12, 21, 1, 0)
    await cm.gate_sleep(False, sleep_fn=lambda s: _noop(slept, s), now_fn=lambda: now["t"], full_seconds=300)
    assert sum(slept) == 300


async def _noop(acc, s):
    acc.append(s)


async def test_gate_sleep_cancellation_propagates(monkeypatch):
    import asyncio
    cm = _settings(monkeypatch, True)
    _row(monkeypatch, lambda: (False, None))

    async def boom(s):
        raise asyncio.CancelledError()
    with pytest.raises(asyncio.CancelledError):
        await cm.gate_sleep(False, sleep_fn=boom, now_fn=lambda: datetime(2026, 12, 21, 5, 40))
