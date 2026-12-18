"""scripts/batch_review.py — request building, redaction, chunking, cost estimate and the
submit/status/collect flow against a fake client (no network, no API key)."""
import importlib.util
import json
import sys
from pathlib import Path
from types import SimpleNamespace as NS

import pytest

SCRIPT = Path(__file__).resolve().parents[2] / "scripts" / "batch_review.py"
spec = importlib.util.spec_from_file_location("batch_review", SCRIPT)
br = importlib.util.module_from_spec(spec)
sys.modules["batch_review"] = br
spec.loader.exec_module(br)


def test_redact_masks_keys_secrets_and_account_ids():
    src = 'api_key = "abcd1234efgh5678"\nkey = "sk-ant-api03-abcdefghij"\nacct = "ZJ6294"\nok = "RELIANCE"'
    out = br.redact(src)
    assert "abcd1234efgh5678" not in out and "sk-ant-api03" not in out and "ZJ6294" not in out
    assert "[REDACTED]" in out and "[ACCT]" in out and "RELIANCE" in out


def test_chunk_small_file_is_one_numbered_chunk():
    chunks = br.chunk_file("a\nb\nc")
    assert chunks == [(1, 3, "    1| a\n    2| b\n    3| c")]


def test_chunk_large_file_overlaps_and_covers_every_line():
    text = "\n".join(f"line{i}" for i in range(br.CHUNK_LINES * 2 + 100))
    chunks = br.chunk_file(text)
    assert len(chunks) >= 3
    assert chunks[0][0] == 1 and chunks[-1][1] == br.CHUNK_LINES * 2 + 100
    for prev, nxt in zip(chunks, chunks[1:]):
        assert nxt[0] <= prev[1]  # overlap, so a defect at a boundary is seen whole once


def test_select_files_skips_secrets_generated_and_tests():
    files = {p.relative_to(br.ROOT).as_posix() for p in br.select_files(br.TASKS["defects"])}
    assert files, "defects task selects backend source files"
    assert not any("secret" in f.lower() or "/tests/" in f or "/migrations/" in f for f in files)
    assert not any(f.endswith("secrets.yaml") for f in files)


def test_build_requests_shape_ids_cache_and_schema():
    reqs, index = br.build_requests([br.TASKS["route-security"]], br.DEFAULT_MODEL, limit=2)
    assert reqs and set(index) == {r["custom_id"] for r in reqs}
    for r in reqs:
        assert len(r["custom_id"]) <= 64 and r["custom_id"].replace("-", "").isalnum()
        p = r["params"]
        assert p["model"] == br.DEFAULT_MODEL and p["max_tokens"] == br.MAX_TOKENS
        assert p["system"][0]["cache_control"] == {"type": "ephemeral"}
        assert p["output_config"]["format"]["schema"] is br.FINDINGS_SCHEMA
        assert "tools" not in p  # single-turn, read-only
        assert "ZJ6294" not in json.dumps(p)


def test_test_gaps_attaches_matching_tests_and_docs_drift_attaches_sources():
    t_reqs, _ = br.build_requests([br.TASKS["test-gaps"]], br.DEFAULT_MODEL, limit=1)
    assert "Matching tests:" in t_reqs[0]["params"]["messages"][0]["content"]
    d_reqs, _ = br.build_requests([br.TASKS["docs-drift"]], br.DEFAULT_MODEL, limit=1)
    assert "Source files the document refers to:" in d_reqs[0]["params"]["messages"][0]["content"]


def test_estimate_applies_batch_discount():
    reqs, _ = br.build_requests([br.TASKS["route-security"]], "claude-sonnet-5-5", limit=1)
    est = br.estimate(reqs, "claude-sonnet-5-5")
    full = (est["input_tokens"] * 2.0 + est["output_tokens"] * 10.0) / 1e6
    assert est["usd"] == pytest.approx(round(full * br.BATCH_DISCOUNT, 2), abs=0.01)


def test_split_batches_respects_request_cap(monkeypatch):
    monkeypatch.setattr(br, "MAX_REQUESTS_PER_BATCH", 3)
    parts = br.split_batches([{"custom_id": str(i)} for i in range(7)])
    assert [len(p) for p in parts] == [3, 3, 1]


def test_pick_tasks_rejects_unknown():
    with pytest.raises(SystemExit):
        br.pick_tasks("nope")


def test_submit_refuses_without_yes():
    assert br.cmd_submit(NS(yes=False, tasks="route-security", limit=1, model=br.DEFAULT_MODEL)) == 2


class FakeBatches:
    def __init__(self, results):
        self._results, self.created = results, []

    def create(self, requests):
        self.created.append(requests)
        return NS(id="msgbatch_test", processing_status="in_progress")

    def retrieve(self, bid):
        return NS(id=bid, processing_status="ended",
                  request_counts=NS(processing=0, succeeded=1, errored=1, expired=0))

    def results(self, bid):
        return iter(self._results)


def _msg(text, stop="end_turn"):
    return NS(stop_reason=stop, content=[NS(type="text", text=text)])


def test_submit_then_collect_roundtrip(tmp_path, monkeypatch):
    monkeypatch.setattr(br, "STATE_DIR", tmp_path / "state")
    monkeypatch.setattr(br, "OUT_DIR", tmp_path / "out")
    fake = NS(messages=NS(batches=FakeBatches([])))
    assert br.cmd_submit(NS(yes=True, tasks="route-security", limit=2, model=br.DEFAULT_MODEL), client=fake) == 0
    assert len(fake.messages.batches.created[0]) >= 1
    run = br.latest_run()
    state = json.loads(br.state_path(run).read_text())
    ids = list(state["index"])
    finding = {"line": 7, "severity": "P2", "category": "auth", "summary": "no guard",
               "scenario": "anon GET", "suggested_fix": "add guard"}
    ok = NS(custom_id=ids[0], result=NS(type="succeeded", message=_msg(json.dumps({"findings": [finding], "notes": ""}))))
    bad = NS(custom_id=ids[-1] if len(ids) > 1 else "x", result=NS(type="errored", error=NS(type="invalid_request")))
    fake.messages.batches._results = [bad, ok]  # results arrive in any order
    assert br.cmd_collect(NS(run_id=run), client=fake) == 0
    out = tmp_path / "out" / run
    data = json.loads((out / "findings.json").read_text())
    assert data["findings"][0]["path"] == state["index"][ids[0]]["path"]
    assert "P2" in (out / "route-security.md").read_text()
    assert "Batch review" in (out / "SUMMARY.md").read_text()


def test_parse_result_kinds():
    refused = NS(custom_id="a", result=NS(type="succeeded", message=_msg("", "refusal")))
    assert br.parse_result(refused)[0] == "refused"
    junk = NS(custom_id="a", result=NS(type="succeeded", message=_msg("not json", "max_tokens")))
    assert br.parse_result(junk)[0] == "unparsable"
    expired = NS(custom_id="a", result=NS(type="expired"))
    assert br.parse_result(expired)[0] == "expired"
