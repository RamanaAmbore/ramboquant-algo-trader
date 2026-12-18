#!/usr/bin/env python3
"""Non-urgent code-review jobs on the Message Batches API (50% of standard token prices).

Why this exists: these are single-turn, read-only analyses (no tools, no edits, no test runs) that
nothing is waiting on, so they fit the Batches API: asynchronous, up to 24 h, half price. Anything
interactive or agentic (fixing specs, refactors, deploys) does NOT belong here — it needs a live
loop and stays in Claude Code.

Flow (every step is a separate, explicit command; nothing is sent until `submit --yes`):
  plan     list the tasks, files and an estimated cost. Offline: no network, no API key, no spend.
  submit   build the requests and create the batch(es). Needs --yes and Anthropic credentials.
  status   poll the run's batches.
  collect  download finished results into docs/audits/batch/<run-id>/ (SUMMARY.md, findings.json,
           one <task>.md per task). Errored/expired requests are listed so they can be resubmitted.

Auth: the SDK's zero-arg client (ANTHROPIC_API_KEY, or an `ant auth login` profile). This script never
reads secrets.yaml. Install the SDK once: `pip install -r scripts/requirements-batch.txt`.

Safety: file content leaves the machine, so files that look like secrets are skipped and
credential-shaped strings plus raw broker account ids are redacted before sending (see `redact`).
Review the `plan` output before the first submit.

Usage:
  python scripts/batch_review.py plan   [--tasks defects,docs-drift] [--limit N] [--model ID]
  python scripts/batch_review.py submit --yes [--tasks ...] [--limit N] [--model ID]
  python scripts/batch_review.py status [RUN_ID]
  python scripts/batch_review.py collect [RUN_ID]
"""
from __future__ import annotations

import argparse
import datetime as dt
import json
import re
import sys
from dataclasses import dataclass, field
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
STATE_DIR = ROOT / ".claude" / ".batch-review"
OUT_DIR = ROOT / "docs" / "audits" / "batch"

DEFAULT_MODEL = "claude-sonnet-5-5"
# $/MTok (input, output) at standard rates, cached 2026-10; the batch discount is applied below.
PRICES = {
    "claude-haiku-5-5": (0.10, 0.50),
    "claude-sonnet-5-5": (2.00, 10.00),
    "claude-opus-5-5": (4.00, 20.00),
}
BATCH_DISCOUNT = 0.5
EST_OUTPUT_TOKENS = 2500  # per request, for the cost estimate only
CHARS_PER_TOKEN = 3.5
MAX_FILE_CHARS = 60_000
CHUNK_LINES = 1500
CHUNK_OVERLAP = 60
MAX_REQUESTS_PER_BATCH = 5000
MAX_BYTES_PER_BATCH = 200 * 1024 * 1024
MAX_TOKENS = 16000

SKIP_PARTS = {"node_modules", "venv", ".git", "__pycache__", "build", ".svelte-kit", "generated",
              "htmlcov", "migrations", "static", "test-results"}
SKIP_NAME = re.compile(r"(secret|credential|token_store|\.env|\.pem|\.key|lock\.json|\.min\.|dump\.rdb)", re.I)

REDACTIONS = [
    (re.compile(r"sk-ant-[A-Za-z0-9_\-]{10,}"), "[REDACTED-KEY]"),
    (re.compile(r"(?i)((?:api[_-]?key|secret|token|password|passwd|totp)[\w\"']*\s*[:=]\s*[\"'])([^\"'\s]{8,})([\"'])"),
     r"\1[REDACTED]\3"),
    (re.compile(r"\b[A-Z]{2}\d{4}\b(?=[^\w]|$)"), "[ACCT]"),  # raw Kite-style account ids (ZJ6294)
]

FINDINGS_SCHEMA = {
    "type": "object",
    "properties": {
        "findings": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "line": {"type": "integer"},
                    "severity": {"type": "string", "enum": ["P1", "P2", "P3"]},
                    "category": {"type": "string"},
                    "summary": {"type": "string"},
                    "scenario": {"type": "string"},
                    "suggested_fix": {"type": "string"},
                },
                "required": ["line", "severity", "category", "summary", "scenario", "suggested_fix"],
                "additionalProperties": False,
            },
        },
        "notes": {"type": "string"},
    },
    "required": ["findings", "notes"],
    "additionalProperties": False,
}

COMMON_RULES = (
    "You are reviewing one file (or one chunk of a large file) of RamboQuant, a multi-broker trading "
    "platform (Litestar + async SQLAlchemy backend, SvelteKit/Svelte 5 frontend). You see only this file, "
    "so report only what is visible in it and never guess about code you cannot see. Every finding needs "
    "a concrete failure scenario (inputs or state leading to a wrong result), not a style preference. "
    "Prefer fewer, real findings over many weak ones; an empty list is a valid answer. Line numbers are "
    "from the file as shown. Severity: P1 = can lose money, corrupt P&L/NAV, or leak data; P2 = wrong "
    "behaviour in a realistic case; P3 = maintainability/SSOT/duplication. Never repeat secrets or account "
    "identifiers back; they are already redacted."
)


@dataclass
class Task:
    id: str
    title: str
    globs: list[str]
    focus: str
    extra_context: str = ""  # "tests" -> attach matching test files; "doc-sources" -> files named in a doc
    exclude: list[str] = field(default_factory=list)


TASKS: dict[str, Task] = {t.id: t for t in [
    Task("defects", "Defects, robustness and resiliency (backend)",
         ["backend/api/**/*.py", "backend/brokers/**/*.py", "backend/shared/**/*.py"],
         "Find real defects: unhandled None or missing keys, lots-vs-contracts unit mix-ups, None treated as 0, "
         "silent exception swallowing, missing timeouts or unbounded retries, races in async code, commit gaps, "
         "closed-hours calls that hit a broker, and error paths that return fabricated data.",
         exclude=["backend/tests/**", "backend/**/migrations/**"]),
    Task("frontend-ssot", "Derivations outside the store, duplication, colours (frontend)",
         ["frontend/src/**/*.svelte", "frontend/src/**/*.js"],
         "Find values (P&L, qty/lots, prices, day change, exchange/segment classification, money/date "
         "formatting, account masking) recomputed inside a component instead of read from a shared store or "
         "helper; logic duplicated across modules; $derived/$effect reading non-reactive singletons; module "
         "caches that cache a failure as an empty success; hard-coded colours or z-index where app.css tokens "
         "exist.",
         exclude=["frontend/src/**/__tests__/**", "frontend/src/lib/generated/**"]),
    Task("test-gaps", "Untested branches and missing test cases (backend)",
         ["backend/api/**/*.py", "backend/brokers/**/*.py"],
         "Using the matching test files if any are attached, list the behaviours and branches of this file "
         "that no attached test appears to cover, as concrete test cases (name, setup, expected result). "
         "Report each as a finding with category 'test-gap'; use line = the function's first line.",
         extra_context="tests", exclude=["backend/tests/**"]),
    Task("docs-drift", "Docs that no longer match the code",
         ["docs/reference/*.md", "docs/specs/*.md", "docs/guides/*.md"],
         "Compare the document with the source files attached after it. Report statements that the code "
         "contradicts or no longer supports (renamed functions, removed settings, changed defaults, wrong "
         "file paths). Category 'docs-drift'; line = the document line of the stale statement.",
         extra_context="doc-sources"),
    Task("route-security", "Auth, validation and error-leak review (API routes)",
         ["backend/api/routes/*.py"],
         "Review this route module for: endpoints missing an auth/role guard that sibling endpoints have; "
         "unvalidated account or symbol parameters reaching a broker call; raw exception text returned in "
         "HTTP error detail; cross-account data exposure for non-admin roles; and state-changing GET routes."),
]}


def is_excluded(path: Path, task: Task) -> bool:
    rel = path.relative_to(ROOT).as_posix()
    if SKIP_PARTS & set(path.relative_to(ROOT).parts) or SKIP_NAME.search(path.name):
        return True
    return any(path.match(p) or Path(rel).match(p) for p in task.exclude)


def select_files(task: Task) -> list[Path]:
    seen: dict[Path, None] = {}
    for pattern in task.globs:
        for p in sorted(ROOT.glob(pattern)):
            if p.is_file() and not is_excluded(p, task) and p.stat().st_size > 400:
                seen[p] = None
    return list(seen)


def redact(text: str) -> str:
    for rx, repl in REDACTIONS:
        text = rx.sub(repl, text)
    return text


def number_lines(lines: list[str], start: int) -> str:
    return "\n".join(f"{start + i:>5}| {ln}" for i, ln in enumerate(lines))


def chunk_file(text: str) -> list[tuple[int, int, str]]:
    """Split into (first_line, last_line, numbered_text); small files are one chunk."""
    lines = text.splitlines()
    if len(text) <= MAX_FILE_CHARS and len(lines) <= CHUNK_LINES:
        return [(1, len(lines), number_lines(lines, 1))]
    out, i = [], 0
    while i < len(lines):
        j = min(len(lines), i + CHUNK_LINES)
        out.append((i + 1, j, number_lines(lines[i:j], i + 1)))
        if j == len(lines):
            break
        i = j - CHUNK_OVERLAP
    return out


def matching_tests(path: Path, budget: int = 30_000) -> str:
    stem = path.stem
    found = sorted((ROOT / "backend" / "tests").rglob(f"test_*{stem}*.py"))
    parts, used = [], 0
    for tp in found:
        body = tp.read_text(errors="replace")
        if used + len(body) > budget:
            break
        parts.append(f"--- TEST FILE {tp.relative_to(ROOT).as_posix()} ---\n{redact(body)}")
        used += len(body)
    return "\n\n".join(parts) if parts else "(no matching test files found by name)"


def doc_sources(doc: Path, budget: int = 80_000) -> str:
    refs = dict.fromkeys(re.findall(r"`((?:backend|frontend|scripts)/[\w./\-\[\]()+]+\.(?:py|js|svelte))", doc.read_text()))
    parts, used = [], 0
    for ref in refs:
        p = ROOT / ref
        if not p.is_file() or SKIP_NAME.search(p.name):
            continue
        body = p.read_text(errors="replace")
        if used + len(body) > budget:
            continue
        parts.append(f"--- SOURCE {ref} ---\n{redact(body)}")
        used += len(body)
    return "\n\n".join(parts) if parts else "(the document names no readable source files)"


def user_prompt(task: Task, path: Path, first: int, last: int, numbered: str, chunks: int) -> str:
    rel = path.relative_to(ROOT).as_posix()
    head = f"File: {rel} (lines {first}-{last}" + (f" of a {chunks}-chunk file)" if chunks > 1 else ")")
    extra = ""
    if task.extra_context == "tests":
        extra = "\n\nMatching tests:\n" + matching_tests(path)
    elif task.extra_context == "doc-sources":
        extra = "\n\nSource files the document refers to:\n" + doc_sources(path)
    return f"{head}\n\n{redact(numbered) if task.extra_context != 'doc-sources' else numbered}{extra}"


def system_blocks(task: Task) -> list[dict]:
    text = f"{COMMON_RULES}\n\nTask: {task.title}. {task.focus}"
    return [{"type": "text", "text": text, "cache_control": {"type": "ephemeral"}}]


def build_requests(tasks: list[Task], model: str, limit: int | None) -> tuple[list[dict], dict]:
    """Return (requests, index); index maps custom_id -> {task, path, first, last}."""
    reqs, index, n = [], {}, 0
    for task in tasks:
        files = select_files(task)[: limit or None]
        for path in files:
            raw = path.read_text(errors="replace")
            chunks = chunk_file(raw)
            for first, last, numbered in chunks:
                n += 1
                cid = f"{task.id[:20]}-{n:05d}"
                index[cid] = {"task": task.id, "path": path.relative_to(ROOT).as_posix(), "first": first, "last": last}
                reqs.append({"custom_id": cid, "params": {
                    "model": model, "max_tokens": MAX_TOKENS,
                    "system": system_blocks(task),
                    "output_config": {"effort": "medium", "format": {"type": "json_schema", "schema": FINDINGS_SCHEMA}},
                    "messages": [{"role": "user", "content": user_prompt(task, path, first, last, numbered, len(chunks))}],
                }})
    return reqs, index


def estimate(reqs: list[dict], model: str) -> dict:
    chars = sum(len(json.dumps(r["params"]["messages"])) + len(json.dumps(r["params"]["system"])) for r in reqs)
    in_tok = int(chars / CHARS_PER_TOKEN)
    out_tok = EST_OUTPUT_TOKENS * len(reqs)
    p_in, p_out = PRICES.get(model, PRICES[DEFAULT_MODEL])
    cost = (in_tok * p_in + out_tok * p_out) / 1e6 * BATCH_DISCOUNT
    return {"requests": len(reqs), "input_tokens": in_tok, "output_tokens": out_tok, "usd": round(cost, 2)}


def split_batches(reqs: list[dict]) -> list[list[dict]]:
    batches, cur, size = [], [], 0
    for r in reqs:
        sz = len(json.dumps(r))
        if cur and (len(cur) >= MAX_REQUESTS_PER_BATCH or size + sz > MAX_BYTES_PER_BATCH):
            batches.append(cur)
            cur, size = [], 0
        cur.append(r)
        size += sz
    if cur:
        batches.append(cur)
    return batches


def pick_tasks(arg: str | None) -> list[Task]:
    ids = [t.strip() for t in arg.split(",")] if arg else list(TASKS)
    unknown = [i for i in ids if i not in TASKS]
    if unknown:
        raise SystemExit(f"unknown task(s): {', '.join(unknown)}; available: {', '.join(TASKS)}")
    return [TASKS[i] for i in ids]


def cmd_plan(args) -> int:
    tasks = pick_tasks(args.tasks)
    total = {"requests": 0, "input_tokens": 0, "output_tokens": 0, "usd": 0.0}
    print(f"model: {args.model} (batch price = {int(BATCH_DISCOUNT * 100)}% of standard)\n")
    for task in tasks:
        reqs, _ = build_requests([task], args.model, args.limit)
        est = estimate(reqs, args.model)
        print(f"{task.id:15} {len(select_files(task)):4} files -> {est['requests']:4} requests  ~${est['usd']:<7} {task.title}")
        for k in total:
            total[k] += est[k]
    print(f"\nTOTAL ~{total['requests']} requests, ~{total['input_tokens']:,} input tokens, "
          f"~{total['output_tokens']:,} output tokens (assumed), ~${round(total['usd'], 2)} at batch prices")
    print("Estimate only (chars/3.5, fixed output size). Nothing was sent.")
    return 0


def new_client():
    try:
        import anthropic  # lazy: `plan` works without the SDK
    except ImportError:
        raise SystemExit("anthropic SDK missing: pip install -r scripts/requirements-batch.txt")
    return anthropic.Anthropic()


def state_path(run_id: str) -> Path:
    return STATE_DIR / f"{run_id}.json"


def latest_run() -> str:
    runs = sorted(STATE_DIR.glob("*.json"))
    if not runs:
        raise SystemExit("no batch runs found; run `submit --yes` first")
    return runs[-1].stem


def cmd_submit(args, client=None) -> int:
    if not args.yes:
        print("Refusing to submit without --yes (this sends redacted file contents to the Anthropic API and bills tokens).\n"
              "Run `plan` first, then re-run with --yes.")
        return 2
    tasks = pick_tasks(args.tasks)
    reqs, index = build_requests(tasks, args.model, args.limit)
    est = estimate(reqs, args.model)
    print(f"submitting {est['requests']} requests, ~${est['usd']} estimated at batch prices")
    client = client or new_client()
    run_id = dt.datetime.now().strftime("%Y%m%d-%H%M%S")
    batch_ids = []
    for part in split_batches(reqs):
        batch = client.messages.batches.create(requests=part)
        batch_ids.append(batch.id)
        print(f"  batch {batch.id}: {len(part)} requests ({batch.processing_status})")
    STATE_DIR.mkdir(parents=True, exist_ok=True)
    state_path(run_id).write_text(json.dumps({"run_id": run_id, "model": args.model, "batches": batch_ids,
                                              "index": index, "estimate": est}, indent=1))
    print(f"run id {run_id}; check with `status`, then `collect` (usually under an hour, at most 24 h)")
    return 0


def cmd_status(args, client=None) -> int:
    state = json.loads(state_path(args.run_id or latest_run()).read_text())
    client = client or new_client()
    done = True
    for bid in state["batches"]:
        b = client.messages.batches.retrieve(bid)
        c = b.request_counts
        print(f"{bid}: {b.processing_status}  processing={c.processing} succeeded={c.succeeded} errored={c.errored} expired={c.expired}")
        done &= b.processing_status == "ended"
    print("ready to collect" if done else "still processing")
    return 0


def parse_result(result) -> tuple[str, dict | str]:
    """Return ('ok', parsed_json) or (kind, reason)."""
    kind = result.result.type
    if kind != "succeeded":
        return kind, getattr(getattr(result.result, "error", None), "type", kind)
    msg = result.result.message
    if msg.stop_reason == "refusal":
        return "refused", "model refused"
    text = next((b.text for b in msg.content if b.type == "text"), "")
    try:
        return "ok", json.loads(text)
    except json.JSONDecodeError:
        return "unparsable", f"stop_reason={msg.stop_reason}"


def render_task_md(task_id: str, findings: list[dict]) -> str:
    title = TASKS[task_id].title if task_id in TASKS else task_id
    lines = [f"# {title}", ""]
    for sev in ("P1", "P2", "P3"):
        group = [f for f in findings if f["severity"] == sev]
        if not group:
            continue
        lines += [f"## {sev} ({len(group)})", ""]
        for f in group:
            lines += [f"- **{f['path']}:{f['line']}** [{f['category']}] {f['summary']}",
                      f"  - scenario: {f['scenario']}", f"  - fix: {f['suggested_fix']}"]
        lines.append("")
    return "\n".join(lines)


def cmd_collect(args, client=None) -> int:
    run_id = args.run_id or latest_run()
    state = json.loads(state_path(run_id).read_text())
    client = client or new_client()
    findings, problems = [], []
    for bid in state["batches"]:
        if client.messages.batches.retrieve(bid).processing_status != "ended":
            raise SystemExit(f"batch {bid} is not finished yet; try `status`")
        for res in client.messages.batches.results(bid):  # any order: key by custom_id
            meta = state["index"].get(res.custom_id)
            if not meta:
                continue
            kind, payload = parse_result(res)
            if kind != "ok":
                problems.append({**meta, "custom_id": res.custom_id, "problem": kind, "detail": str(payload)})
                continue
            for f in payload["findings"]:
                findings.append({**f, "task": meta["task"], "path": meta["path"]})
    out = OUT_DIR / run_id
    out.mkdir(parents=True, exist_ok=True)
    (out / "findings.json").write_text(json.dumps({"findings": findings, "problems": problems}, indent=1))
    by_task: dict[str, list[dict]] = {}
    for f in findings:
        by_task.setdefault(f["task"], []).append(f)
    for task_id, fs in by_task.items():
        (out / f"{task_id}.md").write_text(render_task_md(task_id, fs))
    counts = {s: sum(1 for f in findings if f["severity"] == s) for s in ("P1", "P2", "P3")}
    summary = [f"# Batch review {run_id}", "", f"Model: {state['model']}  |  findings: {counts}  |  "
               f"requests with problems: {len(problems)}", "",
               "These are model claims from single-file views. Verify each in the code before acting.", ""]
    for task_id, fs in sorted(by_task.items()):
        summary.append(f"- [{task_id}]({task_id}.md): {len(fs)} findings")
    if problems:
        summary += ["", "## Problems (resubmit these)", ""] + [f"- {p['custom_id']} {p['path']}: {p['problem']} ({p['detail']})" for p in problems]
    (out / "SUMMARY.md").write_text("\n".join(summary) + "\n")
    shown = out.relative_to(ROOT) if out.is_relative_to(ROOT) else out
    print(f"wrote {shown}/ — findings {counts}, problems {len(problems)}")
    return 0


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)
    for name in ("plan", "submit"):
        p = sub.add_parser(name)
        p.add_argument("--tasks")
        p.add_argument("--limit", type=int, help="files per task (smoke tests)")
        p.add_argument("--model", default=DEFAULT_MODEL)
        if name == "submit":
            p.add_argument("--yes", action="store_true")
    for name in ("status", "collect"):
        sub.add_parser(name).add_argument("run_id", nargs="?")
    args = ap.parse_args(argv)
    return {"plan": cmd_plan, "submit": cmd_submit, "status": cmd_status, "collect": cmd_collect}[args.cmd](args)


if __name__ == "__main__":
    sys.exit(main())
