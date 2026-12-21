"""deploy.sh syncs a changed API systemd unit before restarting it (2026-12-21).

The API unit gained `--timeout-graceful-shutdown 15` and TimeoutStopSec to end a 90s SIGTERM hang, but
deploy.sh only synced ramboq_conn.service, so the repo copy never reached the host. Source-scan tests plus a
real run of the sync block with stubbed sudo."""
import subprocess
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
DEPLOY = ROOT / "webhook" / "deploy.sh"


def _src() -> str:
    return DEPLOY.read_text(encoding="utf-8")


def _block() -> str:
    s = _src()
    a = s.index('if echo "$CHANGED" | grep -qx "webhook/${API_SERVICE}"; then')
    b = s.index('echo "[$TS] Restarting $API_SERVICE..."')
    return s[a:b]


def test_sync_block_precedes_the_api_restart_and_reloads_systemd():
    s = _src()
    assert s.index('grep -qx "webhook/${API_SERVICE}"') < s.index('echo "[$TS] Restarting $API_SERVICE..."')
    blk = _block()
    assert "sudo cp" in blk and "/etc/systemd/system/${API_SERVICE}" in blk
    assert "sudo systemctl daemon-reload" in blk


def test_unit_files_carry_the_graceful_shutdown_flags():
    for name in ("ramboq_api.service", "ramboq_dev_api.service"):
        t = (ROOT / "webhook" / name).read_text(encoding="utf-8")
        assert "--timeout-graceful-shutdown" in t and "TimeoutStopSec" in t


def _run(changed: str, tmp_path):
    script = f"""
set -u
TS=t; APP_ROOT=/opt/app; API_SERVICE=ramboq_api.service
CHANGED='{changed}'
sudo() {{ echo "SUDO $*"; }}
{_block()}
echo END
"""
    p = tmp_path / "s.sh"
    p.write_text(script)
    return subprocess.run(["bash", str(p)], capture_output=True, text=True, timeout=20).stdout


def test_changed_unit_is_copied_then_reloaded(tmp_path):
    out = _run("backend/x.py\nwebhook/ramboq_api.service", tmp_path)
    assert "SUDO cp /opt/app/webhook/ramboq_api.service /etc/systemd/system/ramboq_api.service" in out
    assert "SUDO systemctl daemon-reload" in out and out.index("SUDO cp") < out.index("SUDO systemctl daemon-reload")


def test_unrelated_push_does_not_touch_systemd(tmp_path):
    out = _run("backend/x.py\nwebhook/ramboq_dev_api.service", tmp_path)
    assert "SUDO" not in out and "END" in out
