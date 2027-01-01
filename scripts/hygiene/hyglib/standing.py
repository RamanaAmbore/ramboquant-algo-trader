"""The four standing checks: stale code, code that should be reused, values derived outside the stores,
single-source-of-truth breaks. Only what scan.py did not already cover. Read-only, stdlib only (node for the
shared frontend rules). Findings are ONE per occurrence (n=1) with a snippet that survives line moves.
`ctx` needs files(*suffixes, under=), read(path) and tool_errors, so the same code runs on the nightly
worktree and, via scripts/hygiene/standing_check.py, on any two git trees."""
from __future__ import annotations

import ast
import functools
import hashlib
import json
import re
import subprocess
from collections import Counter, defaultdict
from pathlib import Path

from . import core
from .ssot_rules import EXEMPT as SSOT_EXEMPT, RULES as SSOT_RULES

SCRIPTS = Path(__file__).resolve().parents[1]


def _F(check, file, rule, snippet, sev="P3", line=None):
    return {"check": check, "file": file, "rule": rule, "snippet": core.mask_text(str(snippet))[:200],
            "severity": sev, "n": 1, "line": line}


def _is_test(p):
    return "/__tests__/" in p or "/tests/" in p or p.startswith(("frontend/e2e/", "backend/tests/")) \
        or ".test." in p or ".spec." in p


def _is_source(p):
    return "/generated/" not in p and not _is_test(p)


@functools.lru_cache(maxsize=None)
def _parse(src):
    """Parsed once per distinct content: the change-time run scans two mostly identical trees."""
    return ast.parse(src)


def _py_trees(ctx):
    cache = getattr(ctx, "_trees", None)
    if cache is None:
        cache = ctx._trees = []
        for f in ctx.files(".py", under=("backend/", "scripts/")):
            if _is_test(f):
                continue
            try:
                cache.append((f, _parse(ctx.read(f))))
            except SyntaxError:
                ctx.tool_errors.append(f"ast: cannot parse {f}")
    return cache


# ============================================================ 1 stale code
_WORD = re.compile(r"[A-Za-z_]\w*")
_DEF = (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)


@functools.lru_cache(maxsize=None)
def _words(src):
    return Counter(_WORD.findall(src))


def _mentions(ctx):
    """(word counts outside tests, word counts in tests, word -> non-test files naming it)."""
    words, test_words, where = Counter(), Counter(), defaultdict(set)
    for f in ctx.files(".py", ".js", ".mjs", ".svelte", ".yaml", ".yml", ".json", ".sh", ".toml", ".service"):
        if f.endswith(("package-lock.json", "allowlist.json")):
            continue
        found = _words(ctx.read(f))
        if _is_test(f):
            test_words.update(found)
            continue
        words.update(found)
        for w in found:
            where[w].add(f)
    return words, test_words, where


def _candidates(tree):
    """Undecorated, non-dunder top-level definitions, and methods of classes with no base (a subclass method
    may override a framework hook that only the base class calls)."""
    for body in [tree.body] + [c.body for c in tree.body if isinstance(c, ast.ClassDef) and not c.bases]:
        for node in body:
            if isinstance(node, _DEF) and not node.decorator_list and not node.name.startswith(("__", "test_", "visit_", "do_")):
                yield node


def _module_stem(ctx, f):
    """The name other code would import `f` by; None for packages, entry points and scripts."""
    stem = f.rsplit("/", 1)[-1][:-3]
    if not f.startswith("backend/") or stem in ("__init__", "__main__", "app", "conftest"):
        return None
    return None if "__name__ ==" in ctx.read(f) else stem


def check_stale_symbols(ctx):
    """Functions, classes, methods and modules that nothing names. vulture runs at 90 confidence and so never
    reports these. Conservative: ANY other mention (code, string, yaml registry, frontend) keeps a name alive;
    decorated definitions (routes, fixtures, validators) and dunders are never candidates."""
    words, test_words, where = _mentions(ctx)
    defs, out = defaultdict(list), []
    for f, tree in _py_trees(ctx):
        for node in _candidates(tree):
            defs[node.name].append((f, node.lineno))
        stem = _module_stem(ctx, f)
        if stem and not where.get(stem, set()) - {f}:
            out.append(_F("stale_symbols", f, "module-named-nowhere", stem))
    for name, sites in defs.items():
        if words[name] <= len(sites):
            rule = "referenced-only-by-tests" if test_words[name] else "unreferenced-definition"
            out += [_F("stale_symbols", f, rule, name, line=ln) for f, ln in sites]
    return out


# ============================================================ 2 reuse
_JS_FN = re.compile(r"^[ \t]*(?:export\s+)?(?:async\s+)?function\s+(\w+)\s*\([^)]*\)\s*\{", re.M)
MIN_BODY_CHARS = 120


@functools.lru_cache(maxsize=None)
def _py_file_bodies(src):
    out = []
    for node in ast.walk(_parse(src)):
        if not isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            continue
        body = node.body
        if body and isinstance(body[0], ast.Expr) and isinstance(getattr(body[0], "value", None), ast.Constant):
            body = body[1:]
        if len(body) < 2:
            continue
        norm = ast.dump(node.args) + "".join(ast.dump(s) for s in body)
        if len(norm) >= 3 * MIN_BODY_CHARS:
            out.append((node.name, hashlib.sha1(norm.encode()).hexdigest()[:10], node.lineno))
    return tuple(out)


@functools.lru_cache(maxsize=None)
def _js_file_bodies(src):
    src = re.sub(r"/\*[\s\S]*?\*/|(?<![:\\])//[^\n]*", "", src)
    out = []
    for m in _JS_FN.finditer(src):
        depth, i = 1, m.end()
        while i < len(src) and depth:
            depth += {"{": 1, "}": -1}.get(src[i], 0)
            i += 1
        params = m[0][m[0].index("("):]
        norm = re.sub(r"\s+", "", params + src[m.end():i])
        if len(norm) >= MIN_BODY_CHARS:
            out.append((m[1], hashlib.sha1(norm.encode()).hexdigest()[:10], src.count("\n", 0, m.start()) + 1))
    return tuple(out)


def _bodies(ctx):
    for f, _ in _py_trees(ctx):
        for name, digest, line in _py_file_bodies(ctx.read(f)):
            yield "py", f, name, digest, line
    for f in ctx.files(".js", ".svelte", under=("frontend/src/",)):
        if _is_source(f):
            for name, digest, line in _js_file_bodies(ctx.read(f)):
                yield "js", f, name, digest, line


def check_dup_functions(ctx):
    """Whole functions with identical parameters and body, including ones below jscpd's token floor."""
    groups = defaultdict(list)
    for lang, f, name, digest, line in _bodies(ctx):
        groups[(lang, digest)].append((f, name, line))
    out = []
    for (_, digest), sites in groups.items():
        # every copy after the first: removing them is the fix
        for f, name, line in sorted(sites)[1:]:
            out.append(_F("dup_functions", f, "identical-function-body", f"{name} {digest}", line=line))
    return out


# ============================================================ 3 derived outside the stores
_PRICE = r"[\w.?]*\b(?:ltp|last_price|lastPrice)\b"
_BASE = r"[\w.?]*\b(?:close|prev_close|previous_close|close_price|avg|avg_cost|average_price|avg_price)\b"
_QTY = r"[\w.?]*\b(?:qty|quantity|net_qty)\b"
_DERIVE = {
    "inline-pnl-arithmetic": re.compile(rf"\(\s*(?:Number\()?{_PRICE}\)?\s*-\s*(?:Number\()?{_BASE}\)?\s*\)\s*\*"),
    "inline-market-value": re.compile(
        rf"(?:{_PRICE}\)?\s*\*\s*(?:Number\()?{_QTY})|(?:{_QTY}\)?\s*\*\s*(?:Number\()?{_PRICE})"),
    "inline-change-percent": re.compile(rf"-\s*{_BASE}\s*\)\s*/\s*{_BASE}[^;\n]{{0,20}}\*\s*100"),
    "book-fetch-outside-store": re.compile(r"(?<![\w.])fetch(?:Positions|Holdings|Funds)\s*\("),
}
# the store / derivation layer itself
_DERIVE_OWNERS = ("frontend/src/lib/data/", "frontend/src/lib/api.js", "frontend/src/lib/generated/")


def check_derivation(ctx):
    out, sources = [], {}
    for f in ctx.files(".svelte", ".js", under=("frontend/src/",)):
        if not _is_source(f):
            continue
        sources[f] = ctx.read(f)
        if f.startswith(_DERIVE_OWNERS):
            continue
        for no, line in enumerate(sources[f].splitlines(), 1):
            code = line.strip()
            if code.startswith(("//", "*", "/*", "<!--")):
                continue
            for rule, rx in _DERIVE.items():
                out += [_F("derivation", f, rule, code, line=no) for _ in rx.finditer(code)]
    # the push ratchet's rules: allow-listed debt shows in the totals, a growth shows as NEW
    try:
        p = subprocess.run(["node", str(SCRIPTS / "ssot_scan.mjs")], input=json.dumps(sources), capture_output=True,
                           text=True, timeout=120, check=True)
        out += [_F("derivation", r["file"], f"guard-{r['rule']}", r["snippet"]) for r in json.loads(p.stdout)]
    except Exception:
        ctx.tool_errors.append("ssot_scan.mjs: no usable output (node missing?)")
    return out


# ============================================================ 4 single source of truth
_COALESCE = re.compile(r"(?i)\bcoalesce\(\s*(?:\w+\.)*previous_close\s*,\s*(?:\w+\.)*ltp\b")
_NFO_FIRST = re.compile(r"\(\s*['\"]NFO['\"]")
_JS_CONST = re.compile(r"^(?:export\s+)?const\s+([A-Z][A-Z0-9_]{3,})\s*=\s*([^;\n]+?);?\s*$", re.M)


_TRIVIAL_JS = ("[]", "{}", "newMap()", "newSet()", "newWeakMap()", "0", "1", "null", "false", "true", "''", '""')


def _trivial(v):
    """Empty containers and 0/1/None/bool/"" (module state, counters), not a value with one owner."""
    if isinstance(v, ast.Constant):
        return v.value in (None, 0, 1, "")
    if isinstance(v, ast.Call):
        return not v.args and not v.keywords
    return isinstance(v, (ast.Dict, ast.List, ast.Set, ast.Tuple)) and not (getattr(v, "elts", None) or getattr(v, "keys", None))


def _constants(ctx):
    for f, tree in _py_trees(ctx):
        for node in tree.body:
            if not isinstance(node, (ast.Assign, ast.AnnAssign)) or node.value is None:
                continue
            for t in node.targets if isinstance(node, ast.Assign) else [node.target]:
                if isinstance(t, ast.Name) and re.fullmatch(r"_?[A-Z][A-Z0-9_]{3,}", t.id) and not _trivial(node.value):
                    yield "py", f, t.id, ast.dump(node.value), node.lineno
    for f in ctx.files(".js", ".svelte", under=("frontend/src/",)):
        if not _is_source(f):
            continue
        src = ctx.read(f)
        if f.endswith(".svelte"):
            src = "\n".join(re.findall(r"<script[^>]*>([\s\S]*?)</script>", src))
            src = re.sub(r"(?m)^  ", "", src)
        for m in _JS_CONST.finditer(src):
            # multi-line values cannot be compared; empty/trivial ones are not a shared fact
            if not m[2].endswith(("{", "[", "(")) and re.sub(r"\s+", "", m[2]) not in _TRIVIAL_JS:
                yield "js", f, m[1], re.sub(r"\s+", "", m[2]), None


def check_ssot_extra(ctx):
    out = []
    consts = defaultdict(list)
    for lang, f, name, value, line in _constants(ctx):
        consts[(lang, name)].append((f, value, line))
    for (_, name), sites in consts.items():
        if len({f for f, _, _ in sites}) < 2:
            continue
        values = Counter(v for _, v, _ in sites)
        for f, v, line in sites:
            if values[v] > 1:
                out.append(_F("ssot_extra", f, "constant-defined-in-several-files", name, line=line))
            elif not name.startswith("_"):
                out.append(_F("ssot_extra", f, "constant-name-with-different-values", name, sev="P2", line=line))
    for f in ctx.files(".py", under=("backend/",)):
        if _is_test(f) or f in SSOT_EXEMPT:
            continue
        src = ctx.read(f)
        lines = src.splitlines()

        def add(rule, m, sev="P3"):
            no = src.count("\n", 0, m.start()) + 1
            out.append(_F("ssot_extra", f, rule, lines[no - 1].strip(), sev=sev, line=no))

        prefixes, rx = SSOT_RULES["ohlc_close"]
        if f.startswith(prefixes):
            for m in rx.finditer(src):
                add("guard-ohlc_close", m)
        for m in SSOT_RULES["exchange_tuple"][1].finditer(src):
            if not _NFO_FIRST.match(m[0]):  # the NFO-first tuple is already reported as ssot/exchange-tuple
                add("guard-exchange_set", m)
        # CLAUDE.md "Critical math guards": prev_close is daily_book.ltp, never COALESCE(previous_close, ltp)
        for m in _COALESCE.finditer(src):
            if not lines[src.count("\n", 0, m.start())].lstrip().startswith("#"):
                add("prev-close-coalesce", m, "P2")
    return out


CHECKS = {"stale_symbols": check_stale_symbols, "dup_functions": check_dup_functions,
          "derivation": check_derivation, "ssot_extra": check_ssot_extra}


# ============================================================ baseline seeding
# id ("check" or "check/rule") -> the check that must have run cleanly. Each is recorded into an existing
# baseline ONCE, so a newly added check does not report its whole backlog as NEW on its first night.
SEEDS = {**{c: c for c in CHECKS}, "similar_frontend": "similar_frontend", "dup_code/duplicate-block-full": "dup_code"}


def seed_baseline(baseline, findings, clean):
    """Mutates `baseline`; returns the ids seeded now. Other fingerprints are never touched."""
    seeded = baseline.setdefault("seeded", [])
    done = []
    for sid, needs in SEEDS.items():
        if sid in seeded or needs not in clean:
            continue
        check, _, rule = sid.partition("/")
        counts = Counter()
        for f in findings:
            if f["check"] == check and (not rule or f["rule"] == rule):
                counts[core.fingerprint(f)] += f.get("n", 1)
        baseline.setdefault("fingerprints", {}).setdefault(check, {}).update(counts)
        seeded.append(sid)
        done.append(sid)
    return done


# ============================================================ report
TOPICS = ("stale code", "duplicated code to reuse", "derived outside the stores", "single source of truth")
_BY_CHECK = {"stale_python": 0, "stale_frontend": 0, "stale_specs": 0, "stale_symbols": 0, "tokens_unused": 0,
             "dup_code": 1, "dup_functions": 1, "similar_frontend": 1, "shared_drift": 1, "derivation": 2,
             "ssot": 3, "ssot_extra": 3, "settings": 3, "tokens_duplicate": 3}
_SSOT_IS_DERIVATION = ("ce-pe-regex", "local-helper-copy", "derived-reads-singleton")


def topic_of(f):
    if f["check"] == "ssot" and f["rule"] in _SSOT_IS_DERIVATION:
        return 2
    return _BY_CHECK.get(f["check"])


def standing_section(findings, new, top=5):
    """Markdown lines: new / total per topic and its first NEW items, so the other checks cannot crowd them out."""
    total, fresh, items = Counter(), Counter(), defaultdict(list)
    for f in findings:
        total[topic_of(f)] += f.get("n", 1)
    for f in sorted(new, key=lambda f: f["severity"]):
        t = topic_of(f)
        if t is not None:
            fresh[t] += f.get("n", 1)
            items[t].append(f"- {TOPICS[t]}: {f['check']}/{f['rule']} `{f['file']}` {f['snippet'][:80]}")
    lines = ["", "## Standing checks", "", "| topic | new | total |", "|---|---|---|"]
    lines += [f"| {name} | {fresh[i]} | {total[i]} |" for i, name in enumerate(TOPICS)]
    for i in range(len(TOPICS)):
        lines += list(dict.fromkeys(items[i]))[:top]
    return lines
