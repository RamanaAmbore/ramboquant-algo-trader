"""A stale-data alert for one exchange must not silence the other's (#110)."""
from types import SimpleNamespace
from unittest.mock import patch

from backend.api.algo import expiry_frame_flags as ff


def test_each_exchange_has_its_own_alert_episode():
    episodes = []
    with patch.object(ff, "degraded_frames", return_value=[("DH1234", ["fetch_failed"])]), \
         patch.object(ff, "send_expiry_action_alert",
                      side_effect=lambda *a, **k: episodes.append(k["episode"])):
        for exchange in ("NFO", "MCX"):
            ff.report_degraded_position_frames(
                None, SimpleNamespace(_position_frames=[]), SimpleNamespace(now=None), [exchange])
    assert len(set(episodes)) == 2
