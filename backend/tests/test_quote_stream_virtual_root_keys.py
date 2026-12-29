"""The SSE snapshot carries "vr_<token>" alias keys; the closed-exchange filter must take them."""
import pytest

from backend.api.routes import quote_stored

pytestmark = pytest.mark.asyncio


async def test_alias_keys_follow_their_token(monkeypatch):
    async def dropped(tok):
        assert isinstance(tok, int)
        return tok == 222

    monkeypatch.setattr(quote_stored, "_tick_dropped", dropped)
    snap = {111: {"ltp": 1}, "vr_111": {"ltp": 1}, 222: {"ltp": 2}, "vr_222": {"ltp": 2}}

    assert list(await quote_stored._open_ticks(snap)) == [111, "vr_111"]
