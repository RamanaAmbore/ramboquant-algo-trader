"""GAP-48/56/57/58/60: stale comments, config drift and doc conflicts (#25)."""
import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]


def _read(rel):
    return (ROOT / rel).read_text()


def test_hygiene_wall_cap_single_value():
    import yaml
    from scripts.hygiene.hyglib import core
    yaml_cap = yaml.safe_load(_read("scripts/hygiene/hygiene.yaml"))["schedule"]["wall_cap_hours"]
    assert core.DEFAULTS["schedule"]["wall_cap_hours"] == yaml_cap == 9
    assert f"{yaml_cap}h wall cap" in _read("scripts/hygiene/run.sh")


def test_tlm_cron_one_schedule():
    guide, readme = _read("docs/guides/TLM_GUIDE.md"), _read("tools/tlm/README.md")
    assert "33 10 * * 1-5" in guide and "33 10 * * 1-5" in readme
    assert "08:45 IST" not in readme


def test_stale_fixed_time_comments_removed():
    for rel in ("backend/brokers/kite_ticker.py",):
        assert "Called at 16:15 IST" not in _read(rel)
    assert "45-min" not in _read("backend/api/background_tasks/lifecycle.py")
    assert "settlement pass at 16:15 / 00:15" not in _read("backend/api/background_tasks/lifecycle.py")
    assert "NSE at 16:15 IST" not in _read("backend/api/background_tasks/session_cycle.py")


def test_prev_close_fix_comment_matches_fail_closed_code():
    src = _read("backend/api/algo/daily_snapshot.py")
    assert "Fail-open when cache is empty" not in src and "NOT fail-open" in src


def test_claude_market_due_check_uses_ist_clock_not_local_calendar():
    plist = _read("scripts/com.ramboq.claude-market.plist")
    assert "StartCalendarInterval" not in re.sub(r"<!--.*?-->", "", plist, flags=re.S)
    sh = _read("scripts/claude_market_agent.sh")
    assert "TZ=Asia/Kolkata" in sh and "0545" in sh


def test_claude_market_wrapper_is_bounded_and_durable():
    sh = _read("scripts/claude_market_agent.sh")
    assert "-lt 0645" in sh and "MAX_TRIES" in sh          # window ends at the Gemini deadline, capped tries
    assert "/tmp/claude_market_done" not in sh and ".local/state/ramboq" in sh
    import subprocess
    assert subprocess.run(["zsh", "-n", str(ROOT / "scripts/claude_market_agent.sh")]).returncode == 0
