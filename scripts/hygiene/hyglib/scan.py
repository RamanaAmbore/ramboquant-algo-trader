"""Read-only scan checks. Every check returns a list of finding dicts
{check, file, rule, snippet, severity, n, line}. Snippets pass through mask_text (account ids / secrets).
Tool problems never raise: they are appended to `ToolErrors` and the check yields what it could."""
from __future__ import annotations

import json
import re
import subprocess
import sys
from collections import Counter, defaultdict
from pathlib import Path

from . import core, similar, standing



def tools_dir(repo):
    """tools/hygiene of `repo`; a linked worktree has no .venv (gitignored), so use the main checkout's (#59)."""
    local = Path(repo) / "tools" / "hygiene"
    if (local / ".venv" / "bin").is_dir():
        return local
    r = subprocess.run(["git", "-C", str(repo), "rev-parse", "--path-format=absolute", "--git-common-dir"],
                       capture_output=True, text=True)
    main = Path(r.stdout.strip()).parent / "tools" / "hygiene"
    return main if r.returncode == 0 and (main / ".venv" / "bin").is_dir() else local


TOOLS = tools_dir(core.REPO)
PYBIN = TOOLS / ".venv" / "bin"
NODEBIN = TOOLS / "node_modules" / ".bin"


class Ctx:
    def __init__(self, root, cfg=None):
        self.root = Path(root)
        self.cfg = cfg or core.DEFAULTS
        self.tool_errors = []
        self._files = None

    def files(self, *suffixes, under=()):
        if self._files is None:
            out = subprocess.run(["git", "-C", str(self.root), "ls-files"], capture_output=True, text=True).stdout
            self._files = [f for f in out.splitlines() if (self.root / f).is_file()]
        return [f for f in self._files if f.endswith(suffixes or ("",)) and (not under or f.startswith(tuple(under)))]

    def read(self, rel):
        try:
            return (self.root / rel).read_text(errors="replace")
        except Exception:
            return ""

    def run(self, cmd, timeout=600, cwd=None, retries=1):
        rc, out, err, _ = core.run_cmd(cmd, timeout, retries=retries, cwd=cwd or self.root)
        if rc in (124, 127):
            self.tool_errors.append(f"{Path(cmd[0]).name}: {'timeout' if rc == 124 else 'not installed'}")
        return rc, out, err


def _rel(ctx, p):
    try:
        return str(Path(p).resolve().relative_to(ctx.root.resolve()))
    except Exception:
        return str(p)


def F(check, file, rule, snippet="", sev="P3", n=1, line=None):
    return {"check": check, "file": file, "rule": rule, "snippet": core.mask_text(str(snippet))[:200],
            "severity": sev, "n": n, "line": line}


def is_test(p):
    return "/__tests__/" in p or "/tests/" in p or p.startswith(("frontend/e2e/", "backend/tests/")) or ".test." in p or ".spec." in p


def is_generated(p):
    return "/generated/" in p or p.endswith((".min.js", "package-lock.json")) or "/data/" in p and p.startswith("frontend/src/lib/data/") and False


# ============================================================ duplicated code
def check_dup_code(ctx):
    out = []
    ign = "**/__tests__/**,**/tests/**,**/generated/**,**/*.test.js,**/*.spec.js,**/node_modules/**,**/__pycache__/**"
    # `svelte` covers a component's script, markup and style; jscpd's default size limits (1000 lines / 100kb)
    # skip the largest files, so they are lifted. One report dir per scope: a failed run must not re-read another's.
    for scope, fmt, sub in (("frontend/src", "javascript,typescript,svelte,css", "fe"), ("backend", "python", "be")):
        if not (ctx.root / scope).is_dir():
            continue
        tmp = ctx.root / ".claude" / ".hygiene" / "_jscpd" / sub
        (tmp / "jscpd-report.json").unlink(missing_ok=True)
        ctx.run([str(NODEBIN / "jscpd"), scope, "--silent", "--reporters", "json", "--output", str(tmp),
                 "--min-tokens", str(ctx.cfg["budgets"]["jscpd_min_tokens"]), "--max-lines", "100000",
                 "--max-size", "5mb", "--ignore", ign, "--format", fmt, "--gitignore"], timeout=900)
        rep = core.read_json(tmp / "jscpd-report.json", None)
        if rep is None:
            ctx.tool_errors.append(f"jscpd: no report for {scope}")
            continue
        for d in rep.get("duplicates", []):
            a, b = d["firstFile"]["name"], d["secondFile"]["name"]
            frag = d.get("fragment", "")
            out.append(F("dup_code", a, "duplicate-block-full", f"{b} :: {frag[:120]}", n=1, line=d["firstFile"].get("start")))
    return out


# ============================================================ shared component drift
_LOCAL_CLS = re.compile(r"^\s*\.([a-z][\w-]*-(?:btn|pill|badge))\b[^{]*\{", re.M)
_HANDROLLED = [
    ("hand-rolled-modal", re.compile(r"class=\"[^\"]*\b(?:modal-backdrop|modal-overlay|overlay-backdrop)\b")),
    ("hand-rolled-notice", re.compile(r"class=\"[^\"]*\b(?:notice-box|alert-box|banner-warn)\b")),
    ("hand-rolled-tabs", re.compile(r"class=\"[^\"]*\b(?:tab-bar|tabs-row|tab-strip)\b")),
    ("hand-rolled-toggle", re.compile(r"class=\"[^\"]*\b(?:toggle-switch|switch-track)\b")),
    ("raw-title-attr", re.compile(r"<(?:span|label|th|div)\b[^>]*\btitle=\"[^\"]{6,}\"")),
]
_SVG = re.compile(r"<svg\b[\s\S]*?</svg>")


def check_shared_drift(ctx):
    out = []
    svgs = defaultdict(list)
    for f in ctx.files(".svelte", under=("frontend/src",)):
        src = ctx.read(f)
        if f.endswith(("/Pill.svelte", "/Notice.svelte", "/ModalShell.svelte", "/InfoHint.svelte")):
            continue
        for m in _LOCAL_CLS.finditer(src):
            if m[1] not in ("algo-btn",):
                out.append(F("shared_drift", f, "local-btn-pill-badge-class", m[1]))
        for rule, rx in _HANDROLLED:
            for m in rx.finditer(src):
                out.append(F("shared_drift", f, rule, m[0][:80]))
        for m in _SVG.finditer(src):
            norm = re.sub(r"\s+", " ", m[0])
            if 60 < len(norm) < 1500:
                svgs[norm].append(f)
    for norm, fs in svgs.items():
        if len(fs) >= 3:
            out.append(F("shared_drift", fs[0], "inline-svg-repeated", norm[:100], n=1))
    return out


# ============================================================ CSS variables / tokens
_LIT = {
    "hex": re.compile(r"(?<![\w&/&-])#(?:[0-9a-fA-F]{8}|[0-9a-fA-F]{6}|[0-9a-fA-F]{3})\b"),
    "rgba": re.compile(r"\brgba?\([^)]*\)"),
    "z-index": re.compile(r"z-index\s*:\s*(\d+)"),
    "border-radius": re.compile(r"border-radius\s*:\s*([^;}]+)"),
    "box-shadow": re.compile(r"box-shadow\s*:\s*([^;}]+)"),
    "font-size": re.compile(r"font-size\s*:\s*(\d[^;}]*)"),
}
_VARDEF = re.compile(r"^\s*(--[\w-]+)\s*:\s*([^;]+);", re.M)


def token_values(ctx):
    css = ctx.read("frontend/src/app.css")
    vals = defaultdict(list)
    for m in _VARDEF.finditer(css):
        vals[re.sub(r"\s+", "", m[2].lower())].append(m[1])
    return css, vals


def check_css_vars(ctx):
    out = []
    css, vals = token_values(ctx)
    repeats = Counter()
    for f in ctx.files(".svelte", ".css", under=("frontend/src",)):
        if f.endswith("app.css"):
            continue
        src = ctx.read(f)
        css_part = src if f.endswith(".css") else "\n".join(re.findall(r"<style[^>]*>([\s\S]*?)</style>", src))
        public = "(public)" in f or "pub-viewport" in css_part
        for rule, rx in _LIT.items():
            c = Counter()
            for m in rx.finditer(css_part):
                lit = re.sub(r"\s+", "", (m[0] if rule in ("hex", "rgba") else m[1]).lower())
                c[lit] += 1
            for lit, n in c.items():
                tok = vals.get(lit) if rule in ("hex", "rgba") else None
                sug = f" ->var({tok[0]})" if tok else ""
                out.append(F("css_literals", f, f"raw-{rule}", f"{lit}{sug}{' [public]' if public else ''}", n=n))
                repeats[(rule, lit)] += n
    for (rule, lit), n in repeats.items():
        if n >= ctx.cfg["budgets"]["token_candidate_min_repeats"] and rule in ("hex", "rgba", "box-shadow", "border-radius"):
            out.append(F("token_candidates", "frontend/src/app.css", f"repeated-{rule}", f"{lit} x{n}"))
    # unused / duplicate tokens
    blob = "\n".join(ctx.read(f) for f in ctx.files(".svelte", ".css", ".js", ".html", under=("frontend/src",)))
    for name in set(re.findall(r"^\s*(--[\w-]+)\s*:", css, re.M)):
        if f"var({name}" not in blob and not re.search(re.escape(name) + r"\b(?!\s*:)", blob.replace(css, "")):
            out.append(F("tokens_unused", "frontend/src/app.css", "unused-token", name))
    for v, names in vals.items():
        if len(set(names)) > 1 and not v.startswith("var("):
            out.append(F("tokens_duplicate", "frontend/src/app.css", "duplicate-value", f"{v}: {','.join(sorted(set(names)))}"))
    # cream-theme gaps: --algo-* colour tokens with no --cream-* counterpart
    algo = {n[7:] for n in re.findall(r"^\s*(--algo-[\w-]+)\s*:", css, re.M)}
    cream_body = " ".join(re.findall(r"--cream-[\w-]+", css))
    for t in sorted(algo):
        if t.split("-")[0] in ("amber", "cyan", "sky", "green", "red") and f"--cream-{t}" not in cream_body:
            out.append(F("cream_gaps", "frontend/src/app.css", "no-cream-counterpart", f"--algo-{t}", sev="P3"))
    # off-640 chrome breakpoints
    for f in ctx.files(".svelte", ".css", under=("frontend/src",)):
        for m in re.finditer(r"@media[^{]*max-width:\s*(\d+)px", ctx.read(f)):
            if m[1] != "640":
                out.append(F("breakpoints", f, f"off-640:{m[1]}", m[0]))
    return out


def check_stylelint(ctx):
    cfgp = TOOLS / "stylelint.config.json"
    rc, so, se = ctx.run([str(NODEBIN / "stylelint"), "--config", str(cfgp), "--formatter", "json", "src/**/*.svelte"],
                         timeout=600, cwd=ctx.root / "frontend", retries=0)
    out = []
    try:
        for fr in json.loads(so or se or "[]"):
            for w in fr.get("warnings", []):
                out.append(F("stylelint", _rel(ctx, fr.get("source")),
                             w.get("rule", "?"), w.get("text", "")[:100], line=w.get("line")))
    except Exception:
        ctx.tool_errors.append("stylelint: unparsable output")
    return out


# ============================================================ SSOT patterns
_SSOT = [
    ("ce-pe-regex", "frontend/src", (".svelte", ".js"), re.compile(r"/\(?CE\|PE\)?\$/|/CE\$/|/PE\$/|endsWith\(['\"](?:CE|PE)['\"]\)")),
    ("naive-now", "backend/api", (".py",), re.compile(r"\b(?:date\.today\(\)|datetime\.now\(\))")),
    ("exchange-tuple", "backend", (".py",), re.compile(r"\(\s*['\"]NFO['\"]\s*,\s*['\"](?:BFO|MCX|NSE|BSE)['\"]")),
    ("exchange-tuple", "frontend/src", (".svelte", ".js"), re.compile(r"\[\s*['\"]NFO['\"]\s*,\s*['\"](?:BFO|MCX|NSE|BSE)['\"]")),
    ("detail-str-e", "backend", (".py",), re.compile(r"detail\s*=\s*str\(\s*e\s*\)")),
    ("local-helper-copy", "frontend/src", (".svelte", ".js"), re.compile(r"(?:function|const)\s+(?:_fmtInr|todayIST|isRealAcct|fmtMoney)\b")),
    ("derived-reads-singleton", "frontend/src", (".svelte",), re.compile(r"\$derived\(\s*(?:localStorage|sessionStorage)\b")),
]
_SSOT_EXEMPT = ("backend/shared/exchanges.py", "frontend/src/lib/data/exchanges", "frontend/src/lib/format.js")


def check_ssot(ctx):
    out = []
    for rule, root, sfx, rx in _SSOT:
        for f in ctx.files(*sfx, under=(root + "/",)):
            if is_test(f) or f.startswith(_SSOT_EXEMPT) or f in _SSOT_EXEMPT or "/generated/" in f:
                continue
            src = ctx.read(f)
            ms = list(rx.finditer(src))
            if ms:
                out.append(F("ssot", f, rule, ms[0][0], n=len(ms), sev="P2" if rule in ("detail-str-e", "naive-now") else "P3"))
    return out


# ============================================================ stale code
_VULTURE_WL = ("DSL", "registry", "grammar", "route", "handler", "seed", "builtin")


def check_stale_python(ctx):
    out = []
    wl = core.REPO / "scripts" / "hygiene" / "vulture_whitelist.py"
    rc, so, _ = ctx.run([str(PYBIN / "vulture"), "backend", "scripts", str(wl), "--min-confidence", "90",
                         "--exclude", "*/tests/*,*/__pycache__/*"], timeout=300, retries=0)
    for ln in so.splitlines():
        m = re.match(r"(.+?):(\d+): (.+) \((\d+)% confidence\)", ln)
        if m and not any(w in m[3].lower() for w in ("test_",)):
            out.append(F("stale_python", m[1], "vulture", m[3], line=int(m[2])))
    rc, so, _ = ctx.run([str(PYBIN / "ruff"), "check", "--select", "F401,F841", "--output-format", "json", "--no-cache",
                         "--isolated", "backend/api", "backend/shared", "backend/brokers", "scripts"], timeout=300, retries=0)
    try:
        for d in json.loads(so or "[]"):
            fn = _rel(ctx, d["filename"])
            if fn.endswith("__init__.py"):
                continue
            out.append(F("stale_python", fn, d["code"], d["message"], line=d["location"]["row"]))
    except Exception:
        ctx.tool_errors.append("ruff: unparsable output")
    return out


def check_stale_frontend(ctx):
    out = []
    rc, so, se = ctx.run([str(NODEBIN / "knip"), "--reporter", "json", "--no-exit-code", "--no-progress"],
                         timeout=600, cwd=ctx.root / "frontend", retries=0)
    try:
        j = json.loads(so)
        for item in j.get("files", []):
            out.append(F("stale_frontend", "frontend/" + (item if isinstance(item, str) else item.get("name", "?")), "knip-unused-file"))
        for it in j.get("issues", []):
            for k in ("exports", "dependencies", "devDependencies"):
                for e in it.get(k, []):
                    out.append(F("stale_frontend", "frontend/" + it.get("file", "?"), f"knip-unused-{k}", e.get("name", "?")))
    except Exception:
        ctx.tool_errors.append("knip: no usable JSON (see stale_frontend degraded)")
    # specs referencing deleted source files
    for f in ctx.files(".js", under=("frontend/e2e/", "frontend/src/lib/__tests__/")):
        src = ctx.read(f)
        for m in re.finditer(r"""['"]((?:\.\./)+(?:src/)?(?:lib|routes)/[\w./()\[\]-]+\.(?:svelte|js))(?:\?raw)?['"]""", src):
            tgt = (ctx.root / f).parent / m[1]
            if not tgt.resolve().exists() and not m[1].startswith("$"):
                out.append(F("stale_specs", f, "spec-references-missing-file", m[1]))
    return out


_BT = re.compile(r"`((?:backend|frontend|scripts|docs|tools)/[\w./()\[\]-]+\.(?:py|js|svelte|md|sh|yaml|mjs|json))`")


def check_docs_refs(ctx):
    out = []
    for f in ctx.files(".md", under=("docs/", "CLAUDE.md", ".claude/commands/")):
        if "/audits/" in f or f.endswith("CLAUDE_HISTORY.md"):
            continue
        for m in _BT.finditer(ctx.read(f)):
            if not (ctx.root / m[1]).exists():
                out.append(F("docs_hygiene", f, "doc-mentions-missing-path", m[1]))
    for f in ctx.files(".md", under=("docs/", "CLAUDE.md")):
        for m in re.finditer(r"\]\((?!https?:|#|mailto:)([^)\s#]+)(?:#[^)]*)?\)", ctx.read(f)):
            if not (ctx.root / f).parent.joinpath(m[1]).exists() and not (ctx.root / m[1]).exists():
                out.append(F("docs_hygiene", f, "broken-relative-link", m[1]))
    for f in ctx.files(".md", under=(".claude/commands/",)):
        for m in re.finditer(r"`((?:scripts|tools|frontend/e2e)/[\w./-]+)`", ctx.read(f)):
            if not (ctx.root / m[1]).exists():
                out.append(F("docs_hygiene", f, "command-references-missing-file", m[1]))
    # memory index (read-only)
    mem = Path.home() / ".claude/projects/-Users-ramanambore-projects-ramboq/memory"
    idx = mem / "MEMORY.md"
    if idx.exists():
        for m in re.finditer(r"\]\(([\w.-]+\.md)\)", idx.read_text()):
            if not (mem / m[1]).exists():
                out.append(F("docs_hygiene", "memory/MEMORY.md", "memory-index-missing-file", m[1]))
    pdf, md = ctx.root / "docs/DESIGN_GUIDE.pdf", ctx.root / "docs/DESIGN_GUIDE.md"
    if md.exists() and pdf.exists() and pdf.stat().st_mtime + 86400 * 14 < md.stat().st_mtime:
        out.append(F("docs_hygiene", "docs/DESIGN_GUIDE.md", "pdf-older-than-md", "PDF >14d older than the markdown"))
    return out


# ============================================================ size / complexity
def check_size(ctx):
    out = []
    allow = core.read_json(core.REPO / "scripts/hygiene/file_size_allowlist.json", {}) or {}
    cur = {}
    for f in ctx.files(".py", ".svelte"):
        if is_generated(f):
            continue
        cur[f] = ctx.read(f).count("\n") + 1
    b = ctx.cfg["budgets"]["file_size"]
    for v in core.file_size_check({k: v for k, v in cur.items() if k in allow or True}, allow.get("files", {}),
                                  b["new_py_max_lines"], b["new_svelte_max_lines"]):
        out.append(F("size", v.split(":")[0], "file-size-ratchet", v))
    big = sum(1 for n in cur.values() if n > 1500)
    out.append(F("size", "(repo)", "files-over-1500-lines", "count", n=big))
    rc, so, _ = ctx.run([str(PYBIN / "radon"), "cc", "backend/", "-s", "-n", "D", "-j"], timeout=300, retries=0)
    try:
        for fn, items in json.loads(so or "{}").items():
            for it in items:
                out.append(F("complexity", fn, f"radon-{it['rank']}", f"{it['name']} cc={it['complexity']}"))
    except Exception:
        ctx.tool_errors.append("radon: unparsable output")
    return out


# ============================================================ dependency health
def check_deps(ctx):
    out = []
    accepted = set()
    try:
        import yaml
        accepted = {a["id"] for a in (yaml.safe_load((core.REPO / "tools/tlm/depscan_accept.yaml").read_text()) or {}).get("accepted", [])}
    except Exception:
        pass
    rc, so, _ = ctx.run([str(PYBIN / "pip-audit"), "-r", "backend/requirements.txt", "-f", "json", "--progress-spinner", "off"],
                        timeout=300, retries=1)
    try:
        for dep in json.loads(so).get("dependencies", []):
            for v in dep.get("vulns", []):
                if v["id"] not in accepted:
                    out.append(F("deps", "backend/requirements.txt", "pip-audit", f"{dep['name']} {v['id']}", sev="P2"))
    except Exception:
        ctx.tool_errors.append("pip-audit: no usable output (offline?)")
    rc, so, _ = ctx.run(["npm", "audit", "--omit=dev", "--json"], timeout=180, cwd=ctx.root / "frontend", retries=1)
    try:
        for name, v in json.loads(so).get("vulnerabilities", {}).items():
            out.append(F("deps", "frontend/package.json", f"npm-audit-{v.get('severity')}", name,
                         sev="P1" if v.get("severity") in ("high", "critical") else "P2"))
    except Exception:
        ctx.tool_errors.append("npm audit: no usable output (offline?)")
    return out


def check_deps_outdated(ctx):
    """Weekly (slow): outdated major versions as info."""
    out = []
    rc, so, _ = ctx.run(["npm", "outdated", "--json"], timeout=180, cwd=ctx.root / "frontend", retries=1)
    try:
        for n, v in json.loads(so or "{}").items():
            if v.get("current") and v.get("latest") and v["current"].split(".")[0] != v["latest"].split(".")[0]:
                out.append(F("deps_outdated", "frontend/package.json", "outdated-major", f"{n} {v['current']}->{v['latest']}", sev="P4"))
    except Exception:
        pass
    return out


# ============================================================ secrets hygiene
_SECRET_LINE = [
    ("aws-key", re.compile(r"\bAKIA[0-9A-Z]{16}\b")),
    ("google-api-key", re.compile(r"\bAIza[0-9A-Za-z_\-]{35}\b")),
    ("private-key", re.compile(r"-----BEGIN [A-Z ]*PRIVATE KEY-----")),
    ("github-token", re.compile(r"\bgh[pousr]_[A-Za-z0-9]{36,}\b")),
    ("assigned-secret", re.compile(r"""(?i)\b(?:api_?key|secret|password|access_token)\b\s*[:=]\s*['"][A-Za-z0-9/+_\-]{20,}['"]""")),
]


def check_secrets(ctx):
    out = []
    for f in ctx.files():
        if f.endswith((".lock", ".png", ".jpg", ".pdf", ".ico", ".woff2", ".svg", ".webp")) or "package-lock" in f:
            continue
        src = ctx.read(f)
        for rule, rx in _SECRET_LINE:
            ms = rx.findall(src)
            if ms and not (is_test(f) and rule == "broker-account-id"):
                out.append(F("secrets", f, rule, "<match redacted>", sev="P3" if is_test(f) else "P1", n=len(ms)))
    acct = re.compile(r"""(?<![\w])(?:ZG|ZJ|DH|GR)\d{4}(?![\w])""")
    for f in ctx.files(".py", ".js", ".svelte", ".md", ".yaml", ".json", ".sh"):
        if is_test(f):
            continue
        k = len(acct.findall(ctx.read(f)))
        if k:
            out.append(F("account_ids", f, "raw-broker-account-id-in-source", "<masked>", sev="P2", n=k))
    gi = ctx.read(".gitignore")
    for need in ("secrets.yaml", ".env"):
        if need not in gi:
            out.append(F("secrets", ".gitignore", "secret-file-not-ignored", need, sev="P2"))
    tracked = [f for f in ctx.files() if f.endswith(("secrets.yaml", ".env", ".pem", ".key"))]
    for t in tracked:
        out.append(F("secrets", t, "tracked-secret-file", t, sev="P1"))
    # history-added lines (last 50 commits)
    rc, so, _ = ctx.run(["git", "-C", str(ctx.root), "log", "-50", "-p", "--no-color", "--format=", "--unified=0"], timeout=120, retries=0)
    hist = Counter()
    for ln in so.splitlines():
        if ln.startswith("+") and not ln.startswith("+++"):
            for rule, rx in _SECRET_LINE[:4]:
                if rx.search(ln):
                    hist[rule] += 1
    for rule, n in hist.items():
        out.append(F("secrets", "(git history, last 50 commits)", f"history-{rule}", "<match redacted>", sev="P1", n=n))
    return out


# ============================================================ git hygiene
def check_git(ctx):
    out = []
    g = lambda *a: subprocess.run(["git", "-C", str(ctx.root), *a], capture_output=True, text=True).stdout
    for blk in g("worktree", "list", "--porcelain").split("\n\n"):
        m = re.search(r"worktree (\S+)", blk)
        if m and "hygiene_wt_" not in m[1] and (m[1].startswith(("/private/tmp", "/tmp", "/private/var")) or "/.claude/worktrees/" in m[1]):
            out.append(F("git_hygiene", m[1], "leaked-worktree", m[1]))
    merged = g("branch", "--merged", "workshop", "--format=%(refname:short)").split()
    for b in merged:
        if b not in ("workshop", "dev", "main") and re.match(r"(refactor|worktree-agent|e2efix|hygiene)/", b) and b != f"hygiene/{core.ist_date()}":
            out.append(F("git_hygiene", "(branches)", "merged-branch", b))
    for b in g("branch", "--format=%(refname:short)").split():
        if b.startswith("worktree-agent-"):
            out.append(F("git_hygiene", "(branches)", "agent-branch-leftover", b))
    for f in ctx.files():
        p = ctx.root / f
        if f.endswith((".pdf", ".png", ".jpg", ".sql", ".dump", ".zip", ".db")) and p.stat().st_size > 500_000:
            out.append(F("git_hygiene", f, "large-binary-tracked", f"{p.stat().st_size // 1024} KB"))
        if f.startswith(("frontend/build/", "frontend/.svelte-kit/", "dist/")):
            out.append(F("git_hygiene", f, "tracked-build-output", f))
    for ln in g("status", "--porcelain").splitlines():
        if ln.startswith("??") and "/" not in ln[3:].rstrip("/"):
            out.append(F("git_hygiene", ln[3:], "untracked-root-clutter", ln[3:]))
    return out


# ============================================================ test health
def check_test_health(ctx):
    out = []
    srcs = ctx.files(".py", ".js", ".svelte")
    changed = subprocess.run(["git", "-C", str(ctx.root), "log", "-30", "--name-only", "--format=@@%h"], capture_output=True, text=True).stdout
    for commit in changed.split("@@")[1:]:
        lines = [l for l in commit.splitlines()[1:] if l.strip()]
        code = [l for l in lines if (l.startswith(("backend/api/", "backend/brokers/")) and l.endswith(".py")) or
                (l.startswith("frontend/src/lib/") and l.endswith((".js", ".svelte")) and "/__tests__/" not in l)]
        tests = [l for l in lines if is_test(l)]
        if code and not tests:
            out.append(F("test_health", f"commit {commit.splitlines()[0]}", "source-change-without-test", f"{len(code)} files"))
    skips = 0
    noassert = []
    for f in ctx.files(".js", under=("frontend/e2e/", "frontend/src/lib/__tests__/")):
        s = ctx.read(f)
        skips += len(re.findall(r"\b(?:test|it|describe)\.(?:skip|fixme)\(|\bxit\(|\bxdescribe\(", s))
        if core.count_tests(s) and core.count_expects(s) == 0:
            noassert.append(f)
    for f in ctx.files(".py", under=("backend/tests/",)):
        s = ctx.read(f)
        skips += len(re.findall(r"@pytest\.mark\.(?:skip|xfail)\b|pytest\.skip\(", s))
        if re.search(r"(?m)^\s*(?:async )?def test_", s) and "assert" not in s and "pytest.raises" not in s:
            noassert.append(f)
    out.append(F("test_health", "(repo)", "skip-xfail-count", "count", n=skips))
    out += [F("test_health", f, "test-file-without-assertions") for f in noassert]
    # flake tracker from nightly history (never auto-skips)
    hist = sorted((core.REPO / ".claude/.nightly-e2e").glob("????-??-??.json"))[-7:]
    fails = Counter()
    for h in hist:
        for sp in (core.read_json(h, {}) or {}).get("failed_specs", []):
            fails[sp if isinstance(sp, str) else sp.get("spec", "?")] += 1
    for sp, n in fails.items():
        if n >= 2:
            out.append(F("test_health", sp, "quarantine-candidate", "flaky"))
    return out


# ============================================================ settings consistency
_GET = re.compile(r"""\bget_(bool|int|str|float)(?:_fresh)?\(\s*['"]([a-z_][\w.]*)['"]\s*(?:,\s*([^)]+?))?\s*\)""")


def check_settings(ctx):
    out = []
    sset = ctx.read("backend/shared/helpers/settings.py")
    seeds = {m[1]: m[3].strip() for m in re.finditer(r"""\(\s*"[\w]+"\s*,\s*"([\w.]+)"\s*,\s*"(\w+)"\s*,\s*([^,]+),""", sset)}
    reads = defaultdict(lambda: defaultdict(list))
    for f in ctx.files(".py", under=("backend/", "scripts/")):
        if is_test(f) or f.endswith("settings.py"):
            continue
        for m in _GET.finditer(ctx.read(f)):
            d = (m[3] or "").strip().rstrip(",").strip()
            if re.fullmatch(r"""True|False|None|-?\d+(?:\.\d+)?|'[^']*'|"[^"]*"|""", d):
                reads[m[2]][d].append(f)
            else:
                reads[m[2]]["<dynamic>"].append(f)
    for key, byd in reads.items():
        byd = {k: v for k, v in byd.items() if k != "<dynamic>"} | ({"<dynamic>": reads[key]["<dynamic>"]} if not [k for k in byd if k != "<dynamic>"] else {})
        if len([k for k in byd if k != "<dynamic>"]) > 1:
            out.append(F("settings", sorted(next(iter(byd.values())))[0], "key-read-with-different-defaults", f"{key}: {sorted(byd)}", sev="P2"))
        if seeds and key not in seeds:
            out.append(F("settings", sorted(next(iter(byd.values())))[0], "key-read-but-not-seeded", key))
    allsrc = "\n".join(ctx.read(f) for f in ctx.files(".py", ".js", ".svelte", under=("backend/", "frontend/src/")) if not f.endswith("settings.py"))
    for key in seeds:
        if key not in allsrc:
            out.append(F("settings", "backend/shared/helpers/settings.py", "seeded-key-never-read", key))
    return out


# ============================================================ backend quality / frontend quality
def check_backend_quality(ctx):
    out = []
    for f in ctx.files(".py", under=("backend/",)):
        if is_test(f):
            continue
        s = ctx.read(f)
        if f.startswith("backend/api/"):
            for m in re.finditer(r"\bfrom backend\.brokers[\w.]* import ([^\n]*\b_\w+)", s):
                out.append(F("backend_quality", f, "api-imports-broker-private", m[1][:60]))
        if f.startswith("backend/brokers/") and re.search(r"^\s*(?:from|import) backend\.api\b", s, re.M):
            out.append(F("backend_quality", f, "broker-imports-api", "backend.api import"))
        n = len(re.findall(r"asyncio\.create_task\(", s))
        if n and "spawn_retained" not in f and not f.endswith("tasks.py"):
            out.append(F("backend_quality", f, "create-task-without-spawn-retained", "create_task", n=n))
        sw = len(re.findall(r"except Exception(?: as \w+)?:\s*\n\s*pass\b", s))
        if sw:
            out.append(F("backend_quality", f, "except-exception-pass", "pass", n=sw))
    routes = [f for f in ctx.files(".py", under=("backend/api/routes/",)) if not f.endswith("__init__.py")]
    guarded = {f for f in routes if re.search(r"guards=|require_|auth_guard|rbac", ctx.read(f))}
    if len(guarded) > len(routes) // 2:
        for f in routes:
            if f not in guarded and re.search(r"@(?:get|post|put|delete|patch)\(", ctx.read(f)):
                out.append(F("backend_quality", f, "route-module-without-auth-guard", "no guards=/require_* found"))
    return out


def check_frontend_quality(ctx):
    out = []
    ctx.run(["npx", "svelte-kit", "sync"], timeout=300, cwd=ctx.root / "frontend", retries=1)
    rc, so, se = ctx.run(["npx", "svelte-check", "--output", "machine"], timeout=900, cwd=ctx.root / "frontend", retries=0)
    warns = Counter()
    for ln in (so + se).splitlines():
        m = re.match(r"\d+ (WARNING|ERROR) \"([^\"]+)\" \d+:\d+ \"([^\"]*)\"", ln)
        if m:
            warns[(m[1], m[2], re.sub(r"\d+", "N", m[3])[:80])] += 1
    for (lvl, f, msg), n in warns.items():
        out.append(F("svelte_check", f, f"{lvl.lower()}:{'a11y' if 'a11y' in msg else 'other'}", msg, n=n, sev="P1" if lvl == "ERROR" else "P3"))
    # routes with no inbound link
    pages = [f for f in ctx.files(".svelte", under=("frontend/src/routes/",)) if f.endswith("+page.svelte")]
    allsrc = "\n".join(ctx.read(f) for f in ctx.files(".svelte", ".js", under=("frontend/src/",)))
    for f in pages:
        route = re.sub(r"/\([\w-]+\)", "", f.split("routes", 1)[1].rsplit("/+page.svelte", 1)[0]) or "/"
        if route != "/" and "[" not in route and f"'{route}'" not in allsrc and f'"{route}"' not in allsrc and f"{route}/" not in allsrc and f"`{route}" not in allsrc:
            out.append(F("frontend_quality", f, "route-without-inbound-link", route))
    return out


def pr_intake_findings(repo, run=subprocess.run):
    """Opt-in (untracked .claude/pr_intake/enabled), read-only, fail-open: never raises, inert without the file."""
    repo = Path(repo)
    if not (repo / ".claude" / "pr_intake" / "enabled").exists():
        return []
    try:
        script = str(repo / "scripts" / "pr_intake.py")
        run([sys.executable, script, "scan"], cwd=repo, capture_output=True, text=True, timeout=300)
        r = run([sys.executable, script, "check"], cwd=repo, capture_output=True, text=True, timeout=120)
        m = re.search(r"undecided: (\d+)", r.stdout or "")
        n = int(m.group(1)) if m else 0
        if r.returncode == 3 and n:
            return [F("pr_intake", ".claude/pr_intake", "undecided-prs", f"{n} open PRs undecided", n=n)]
    except Exception:  # noqa: BLE001 - never fail the stage
        pass
    return []


def check_pr_intake(ctx):
    return pr_intake_findings(core.REPO)


CHECKS = {
    "pr_intake": check_pr_intake, "dup_code": check_dup_code, "shared_drift": check_shared_drift, "css_vars": check_css_vars,
    "stylelint": check_stylelint, "ssot": check_ssot, "stale_python": check_stale_python,
    "stale_frontend": check_stale_frontend, "docs": check_docs_refs, "size": check_size, "deps": check_deps,
    "secrets": check_secrets, "git": check_git, "test_health": check_test_health, "settings": check_settings,
    "backend_quality": check_backend_quality, "frontend_quality": check_frontend_quality,
    **standing.CHECKS,
    similar.CHECK: similar.check_similar_frontend,  # advisory: not in standing_check / pre-push
}
WEEKLY_CHECKS = {"deps_outdated": check_deps_outdated}


def run_scan(root, cfg=None, only=None, weekly=False, log=print, clean=None):
    """`clean` (a set), when given, receives the names of checks that ran with no exception or tool error."""
    ctx = Ctx(root, cfg)
    findings, errors, timings = [], {}, {}
    import time
    todo = dict(CHECKS)
    if weekly:
        todo.update(WEEKLY_CHECKS)
    for name, fn in todo.items():
        if only and name not in only:
            continue
        t = time.time()
        tool_before = len(ctx.tool_errors)
        try:
            r = fn(ctx)
        except Exception as e:  # a broken check degrades, never kills the scan
            r = []
            errors[name] = f"{type(e).__name__}: {e}"
        timings[name] = round(time.time() - t, 1)
        if clean is not None and name not in errors and len(ctx.tool_errors) == tool_before:
            clean.add(name)
        findings += r
        log(f"  scan/{name}: {sum(f['n'] for f in r)} findings in {timings[name]}s")
    return findings, errors, ctx.tool_errors, timings
