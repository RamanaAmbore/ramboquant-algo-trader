"""#202: a missing or empty Playwright report is a failed run; nightly-summary.mjs must leave the queue alone."""
import json
import shutil
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
SUMMARY = ROOT / "frontend/e2e/nightly-summary.mjs"
QUEUE = [{"spec": "e2e/a.spec.js", "first_seen": "d", "last_seen": "d", "consecutive_nights": 1}]
SKIPPED_ONLY = {"suites": [{"file": "a.spec.js", "specs": [
    {"file": "a.spec.js", "title": "x", "tests": [{"status": "skipped", "results": []}]}]}]}
# report content: None = no file at all
BAD = {"missing": None, "empty_file": "", "truncated": '{"suites": [', "no_tests": '{"suites": []}',
       "skipped_only": json.dumps(SKIPPED_ONLY)}

pytestmark = pytest.mark.skipif(shutil.which("node") is None, reason="node not installed")


def run(tmp_path, content, *mode):
    (tmp_path / "queue.json").write_text(json.dumps(QUEUE))
    report = tmp_path / "report.json"
    if content is not None:
        report.write_text(content)
    return subprocess.run(["node", str(SUMMARY), *mode, "--report", str(report), "--dir", str(tmp_path),
                           "--date", "2026-12-31", "--commit", "abc", "--log", str(tmp_path / "log.md")],
                          capture_output=True, text=True)


def queue(tmp_path):
    return json.loads((tmp_path / "queue.json").read_text())


@pytest.mark.parametrize("content", BAD.values(), ids=BAD.keys())
def test_summary_without_a_usable_report_fails_and_keeps_the_queue(tmp_path, content):
    p = run(tmp_path, content)
    assert p.returncode != 0
    assert queue(tmp_path) == QUEUE
    assert not (tmp_path / "2026-12-31.json").exists()  # no 0/0 night to compare the next run against
    assert "FAILED" in (tmp_path / "log.md").read_text()


@pytest.mark.parametrize("content", BAD.values(), ids=BAD.keys())
def test_verify_without_a_usable_report_fails_and_keeps_the_queue(tmp_path, content):
    p = run(tmp_path, content, "--verify")
    assert p.returncode != 0
    assert p.stdout == ""
    assert queue(tmp_path) == QUEUE


def test_verify_with_report_level_errors_keeps_the_queue(tmp_path):
    ok = {"file": "b.spec.js", "title": "y", "tests": [{"status": "expected", "results": [{}]}]}
    report = {"suites": [{"file": "b.spec.js", "specs": [ok]}], "errors": [{"message": "a.spec.js did not load"}]}
    assert run(tmp_path, json.dumps(report), "--verify").returncode != 0
    assert queue(tmp_path) == QUEUE


def test_verify_with_a_real_pass_still_prunes(tmp_path):
    ok = {"file": "a.spec.js", "title": "x", "tests": [{"status": "expected", "results": [{}]}]}
    p = run(tmp_path, json.dumps({"suites": [{"file": "a.spec.js", "specs": [ok]}]}), "--verify")
    assert p.returncode == 0 and p.stdout.strip() == "0"
    assert queue(tmp_path) == []


def test_legacy_runner_stops_when_the_summary_fails():
    text = (ROOT / "scripts/nightly_e2e_runner.sh").read_text()
    assert '--log "$NIGHT_LOG")" || { echo "$OUT"; exit 1; }' in text
