"""The public /health answer deploy_check reads: heartbeat age, and it wins over the
SPA catch-all that answered /health before."""
from unittest.mock import patch

from litestar import Litestar, get
from litestar.testing import TestClient

from backend.api.routes import health


@get("/{path:path}")
async def _spa(path: str) -> str:
    return "<html>"


def test_public_health_carries_the_heartbeat_age_and_beats_the_spa_route():
    with patch.object(health, "heartbeat_age", return_value=7.5), \
         patch.object(health, "heartbeat_ages", return_value={"IN": 7.5}), \
         TestClient(Litestar(route_handlers=[health.public_health, _spa])) as client:
        got = client.get("/health")
    assert got.status_code == 200
    assert got.json() == {"ok": True, "market_cycle_heartbeat_age_s": 7.5,
                          "market_cycle_heartbeats": {"IN": 7.5}}


def test_the_app_registers_it():
    from backend.api.app import app
    assert any(r.path == "/health" for r in app.routes)
