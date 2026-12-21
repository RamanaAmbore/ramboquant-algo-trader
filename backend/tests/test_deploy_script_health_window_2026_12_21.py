"""deploy.sh's post-restart health check must wait long enough for the API's real cold start.

Incident 2026-12-21: three prod deploys logged 'Health check failed ... after 6 attempts' (~1 minute) and
sent a failure alert. systemd needed the full 90s TimeoutStop (the API ignores SIGTERM and is SIGKILLed),
then the new process needed ~4.5 minutes (DB table verify + seeds, host at load avg ~15) before answering.
The window is now time-based (HEALTH_WAIT_SECS, default 600s) and exits on the first healthy answer.
Source-scan tests, same style as the other test_deploy_script_*.py files, plus a real run of the loop.
"""
import re
import subprocess
from pathlib import Path

DEPLOY = Path(__file__).resolve().parents[2] / "webhook" / "deploy.sh"


def _src() -> str:
    return DEPLOY.read_text(encoding="utf-8")


def _loop() -> str:
    src = _src()
    return src[src.index("HEALTH_WAIT_SECS=\"${HEALTH_WAIT_SECS:-"):src.index('if [ "$DEPLOY_STATUS" = "fail" ]')]


def test_default_window_covers_the_observed_cold_start():
    m = re.search(r'HEALTH_WAIT_SECS="\$\{HEALTH_WAIT_SECS:-(\d+)\}"', _src())
    assert m, "HEALTH_WAIT_SECS default not found"
    assert int(m.group(1)) >= 600  # observed cold start ~270s; 2x headroom


def test_loop_is_time_based_not_attempt_count():
    src = _src()
    assert "for i in 1 2 3 4 5 6" not in src
    assert "seq 1 24" not in src
    assert 'while [ $(( $(date +%s) - HEALTH_START )) -lt "$HEALTH_WAIT_SECS" ]' in src


def test_loop_keeps_both_probes_ok_status_and_sleep():
    blk = _loop()
    assert "/api/health" in blk and 'http://127.0.0.1:${PORT}/"' in blk
    assert 'DEPLOY_STATUS="ok"' in blk and "break" in blk
    assert "sleep 5" in blk


def test_failure_message_reports_seconds_and_attempts():
    src = _src()
    assert "after ${HEALTH_WAIT_SECS}s ($i attempts)" in src
    assert "after 6 attempts" not in src


def _run_loop(tmp_path, curl_ok_after, wait):
    """Execute the extracted loop with a stubbed curl that succeeds on the Nth call."""
    blk = _loop()
    script = f"""
set -u
TS=t; PORT=8000; DEPLOY_STATUS=fail
n=0
curl() {{ n=$((n+1)); [ "$n" -ge {curl_ok_after} ]; }}
sleep() {{ :; }}
export HEALTH_WAIT_SECS={wait}
{blk}
echo "STATUS=$DEPLOY_STATUS"
"""
    p = tmp_path / "loop.sh"
    p.write_text(script)
    return subprocess.run(["bash", str(p)], capture_output=True, text=True, timeout=30).stdout


def test_loop_returns_ok_on_first_healthy_answer(tmp_path):
    out = _run_loop(tmp_path, curl_ok_after=1, wait=30)
    assert "STATUS=ok" in out and "attempt 1," in out


def test_loop_gives_up_after_the_window(tmp_path):
    out = _run_loop(tmp_path, curl_ok_after=10**9, wait=1)
    assert "STATUS=fail" in out
