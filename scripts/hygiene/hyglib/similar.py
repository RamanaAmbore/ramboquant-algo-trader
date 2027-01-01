"""Nightly-only, advisory: SIMILAR (not copied) frontend elements that could share one component. Never part of
standing_check or pre-push, and it changes nothing. Three rules, one finding per occurrence (n=1), with no counts
in the snippet so the baseline stays stable:
  similar-subtree     the same element/component skeleton in several places (class names, text, attributes ignored)
  similar-component   two components with near-identical structure
  hand-rolled         raw markup where a shared component exists (named in the finding)"""
from __future__ import annotations

import hashlib
import json
import re
import subprocess
from collections import Counter, defaultdict
from pathlib import Path

from . import core

SCRIPT = Path(__file__).resolve().parents[1] / "similar_tree.mjs"
CHECK = "similar_frontend"
MIN_NODES, MIN_SITES, MIN_FILES = 5, 3, 2
PAIR_MIN_NODES, PAIR_THRESHOLD = 20, 0.8

# (element tags, class pattern, shared component in frontend/src/lib). Modal, notice, tabs, toggle, raw title= and
# local btn/pill/badge classes are shared_drift's; they are not counted again here.
HAND_ROLLED = [
    (("div", "header"), r"(^|-)card-(head|header|hdr)$", "CardHeader"),
    (("span",), r"(^|-)chip$", "Pill"),
    (("select",), None, "Select"),
    (("input[password]",), None, "PasswordInput"),
    (("div", "p", "span", "td"), r"(^|-)(empty|empty-state|no-data)$", "EmptyState"),
    (("div", "span"), r"(^|-)(skeleton|shimmer|loading)$", "LoadingSkeleton"),
    (("span", "button", "i"), r"(^|-)(chevron|caret)$", "DisclosureChevron"),
    (("button",), r"(^|-)refresh(-btn)?$", "RefreshButton"),
    (("button",), r"(^|-)(fullscreen|fs)-btn$", "FullscreenButton"),
    (("button",), r"(^|-)download(-btn)?$", "GridDownloadButton"),
    (("button",), r"(^|-)search-btn$", "GridSearchButton"),
]
# which component the existing shared_drift rules point to (shown in the report; their snippets are unchanged)
DRIFT_COMPONENTS = {"hand-rolled-modal": "ModalShell", "hand-rolled-notice": "Notice",
                    "hand-rolled-toggle": "Switch", "raw-title-attr": "InfoHint"}


def _drift_component(f):
    if f["rule"] == "local-btn-pill-badge-class":  # its snippet is the class name; a button is not a Pill
        return "Pill" if f["snippet"].endswith(("-pill", "-badge")) else "a button style (no component)"
    return DRIFT_COMPONENTS.get(f["rule"])


def _F(file, rule, snippet, line, label, size=1):
    return {"check": CHECK, "file": file, "rule": rule, "snippet": core.mask_text(snippet)[:200], "severity": "P4",
            "n": 1, "line": line, "label": core.mask_text(label)[:160], "size": size}


class _Node:
    __slots__ = ("file", "tag", "classes", "line", "kids", "sig", "size")

    def __init__(self, file, raw):
        self.file, (self.tag, self.classes, self.line) = file, raw[:3]
        self.kids = [_Node(file, k) for k in raw[3]]
        shown = [k for i, k in enumerate(self.kids) if not i or k.sig != self.kids[i - 1].sig]  # a list is one shape
        inner = ",".join(k.sig for k in shown)
        self.sig = hashlib.sha1(f"{self.tag}({inner})".encode()).hexdigest()[:12]
        self.size = 1 + sum(k.size for k in shown)

    def walk(self):
        yield self
        for k in self.kids:
            yield from k.walk()


def _outline(node, depth=2):
    name = node.tag + (f".{node.classes[0]}" if node.classes else "")
    if not depth or not node.kids:
        return name
    kids = list(dict.fromkeys(_outline(k, depth - 1) for k in node.kids))
    return f"{name} > [{', '.join(kids[:4])}{', ...' if len(kids) > 4 else ''}]"


def similar_subtrees(files):
    """Largest repeated skeletons first; an occurrence inside an already reported one is not reported again."""
    groups = defaultdict(list)
    for roots in files.values():
        for root in roots:
            for node in root.walk():
                if node.size >= MIN_NODES:
                    groups[node.sig].append(node)
    out, covered = [], set()
    for sig, nodes in sorted(groups.items(), key=lambda g: (-g[1][0].size, g[0])):
        free = [n for n in nodes if id(n) not in covered]
        if len(free) < MIN_SITES or len({n.file for n in free}) < MIN_FILES:
            continue
        for n in free:
            covered.update(id(d) for d in n.walk())
        label = _outline(free[0])
        out += [_F(n.file, "similar-subtree", f"<{n.tag}> skeleton {sig}", n.line, label, n.size) for n in free]
    return out


def similar_components(files):
    """Jaccard overlap of each component's multiset of subtree shapes."""
    shapes = {}
    for f, roots in files.items():
        nodes = [n for r in roots for n in r.walk()]
        if len(nodes) >= PAIR_MIN_NODES:
            shapes[f] = (Counter(n.sig for n in nodes if n.kids), len(nodes))
    out = []
    names = sorted(shapes)
    for i, a in enumerate(names):
        for b in names[i + 1:]:
            ca, cb = shapes[a][0], shapes[b][0]
            union = sum((ca | cb).values())
            score = sum((ca & cb).values()) / union if union else 0
            if score >= PAIR_THRESHOLD:
                label = f"{a.rsplit('/', 1)[-1]} and {b} share {score:.0%} of their structure"
                out.append(_F(a, "similar-component", b, None, label, min(shapes[a][1], shapes[b][1])))
    return out


def hand_rolled(files, components):
    out = []
    for f, roots in files.items():
        own = f.rsplit("/", 1)[-1][:-len(".svelte")]
        for root in roots:
            for node in root.walk():
                for tags, pattern, comp in HAND_ROLLED:
                    if node.tag not in tags or comp == own or comp not in components:
                        continue
                    hit = next((c for c in node.classes if re.search(pattern, c)), None) if pattern else ""
                    if hit is not None:
                        shown = f"<{node.tag}{'.' + hit if hit else ''}>"
                        out.append(_F(f, "hand-rolled", f"{comp}: {shown}", node.line, f"{shown} could use {comp}"))
                        break
    return out


def parse_trees(ctx, sources):
    """{file: [_Node]} via the Svelte compiler of the installed frontend; problems go to ctx.tool_errors."""
    try:
        p = subprocess.run(["node", str(SCRIPT), str(core.REPO)], input=json.dumps(sources), capture_output=True,
                           text=True, timeout=300, check=True)
        data = json.loads(p.stdout)
    except Exception:
        ctx.tool_errors.append("similar_tree.mjs: no usable output (node or frontend/node_modules missing?)")
        return {}
    for f in data["errors"]:
        ctx.tool_errors.append(f"svelte parse failed: {f}")
    return {f: [_Node(f, raw) for raw in roots] for f, roots in data["trees"].items()}


def check_similar_frontend(ctx):
    sources = {f: ctx.read(f) for f in ctx.files(".svelte", under=("frontend/src/",)) if "/__tests__/" not in f}
    if not sources:
        return []
    files = parse_trees(ctx, sources)
    components = {f.rsplit("/", 1)[-1][:-len(".svelte")] for f in sources if f.startswith("frontend/src/lib/")}
    return similar_subtrees(files) + similar_components(files) + hand_rolled(files, components)


def _group_key(f):
    """Hand-rolled candidates rank by the component they could use (class names are local to each file)."""
    return (f["rule"], f["snippet"].split(":", 1)[0] if f["rule"] == "hand-rolled" else f["snippet"])


def _candidate_line(key, fs, is_new):
    where = [f"{f['file'].removeprefix('frontend/src/')}:{f['line']}" if f["line"] else
             f["file"].removeprefix("frontend/src/") for f in fs]
    more = f" +{len(where) - 4} more" if len(where) > 4 else ""
    count = "pair" if key[0] == "similar-component" else f"{len(fs)}x"
    label = fs[0].get("label") or key[1]
    if key[0] == "hand-rolled":
        shown = Counter(f["snippet"].split(": ", 1)[-1] for f in fs)
        label = (f"could use {key[1]}, in {len({f['file'] for f in fs})} file(s): "
                 + ", ".join(f"{name} {n}" for name, n in shown.most_common(4)) + (", ..." if len(shown) > 4 else ""))
    return f"- {count} {key[0]}{' (NEW)' if is_new else ''}: {label} in {', '.join(where[:4])}{more}"


def reuse_section(findings, new, top=10):
    """Report lines: candidates ranked by repeat count, built from ALL findings so baselined ones stay visible."""
    groups = defaultdict(list)
    for f in findings:
        if f["check"] == CHECK:
            groups[_group_key(f)].append(f)
    if not groups:
        return []
    fresh = {_group_key(f) for f in new if f["check"] == CHECK}
    ranked = sorted(groups.items(), key=lambda g: (-len(g[1]), -g[1][0].get("size", 1), g[0]))
    lines = ["", f"## Frontend reuse candidates (top {top}, advisory)", "",
             "similar-subtree and similar-component have no shared component yet: candidates to extract one.", ""]
    lines += [_candidate_line(key, fs, key in fresh) for key, fs in ranked[:top]]
    drift = Counter()
    for f in findings:
        if f["check"] == "shared_drift" and _drift_component(f):
            drift[_drift_component(f)] += f.get("n", 1)
    if drift:
        lines.append("- shared_drift matches (CSS rules and attributes, not elements): "
                     + ", ".join(f"{n} for {c}" for c, n in drift.most_common()))
    return lines
