"""deploy.sh's post-restart health check must wait long enough for a cold start under build load.

Incident 2026-12-21: a prod deploy logged 'Health check failed ... after 6 attempts' (a ~1 minute window)
and sent a failure alert even though the API came up shortly after; the host was at load average ~15
(build + restart). The window is now 24 attempts. Source-scan test, same style as the other
test_deploy_script_*.py files.
"""
import re
from pathlib import Path

DEPLOY = Path(__file__).resolve().parents[2] / "webhook" / "deploy.sh"


def _src() -> str:
    return DEPLOY.read_text(encoding="utf-8")


def test_health_loop_waits_at_least_24_attempts():
    src = _src()
    m = re.search(r"for i in \$\(seq 1 (\d+)\); do\s*\n\s*if curl -fsS --max-time 5 \"http://127\.0\.0\.1:\$\{PORT\}/api/health\"", src)
    assert m, "health-check loop not found in the expected shape"
    assert int(m.group(1)) >= 24


def test_failure_message_matches_loop_count():
    src = _src()
    n = int(re.search(r"for i in \$\(seq 1 (\d+)\); do\s*\n\s*if curl -fsS --max-time 5 \"http://127\.0\.0\.1:\$\{PORT\}/api/health\"", src).group(1))
    assert f"after {n} attempts" in src
    assert "after 6 attempts" not in src


def test_health_check_still_probes_both_urls_and_sleeps_between_attempts():
    src = _src()
    assert "/api/health" in src and 'http://127.0.0.1:${PORT}/"' in src
    block = src[src.index("seq 1 24"):src.index("after 24 attempts")]
    assert "sleep 5" in block
    assert 'DEPLOY_STATUS="ok"' in block
