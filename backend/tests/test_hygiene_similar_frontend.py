"""Nightly-only advisory check: similar frontend elements that could share a component (hyglib/similar.py)."""
import shutil
import subprocess
import sys
from pathlib import Path


ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "scripts" / "hygiene"))
import standing_check  # noqa: E402
from hyglib import core, scan, similar, standing  # noqa: E402


def _node(tag, *kids, cls=(), line=1):
    return [tag, list(cls), line, list(kids)]


def _files(**trees):
    return {f"frontend/src/{k}.svelte": [similar._Node(f"frontend/src/{k}.svelte", r) for r in v] for k, v in trees.items()}


def _card(prefix, line=1):
    return _node("div", _node("h2", _node("span")), _node("ul", _node("li", _node("b"), _node("i"))),
                 cls=[f"{prefix}-card"], line=line)


def test_same_shape_with_other_class_names_is_grouped_once_at_the_largest_subtree():
    got = similar.similar_subtrees(_files(A=[_card("a", 3)], B=[_card("b", 7)], C=[_card("c", 9)]))
    assert len(got) == 3 and len({(f["rule"], f["snippet"]) for f in got}) == 1  # nested ul/li not repeated
    assert [f["line"] for f in got] == [3, 7, 9]


def test_a_repeated_row_counts_as_one_shape_and_other_structure_is_not_grouped():
    def table(rows):
        return _node("table", _node("thead", _node("tr", _node("th"))), _node("tbody", *[_node("tr", _node("td"))] * rows))

    assert len(similar.similar_subtrees(_files(A=[table(1)], B=[table(4)], C=[table(2)]))) == 3
    other = _node("section", _node("p"), _node("p"), _node("a"), _node("button"), _node("em"))
    assert similar.similar_subtrees(_files(A=[_card("a")], B=[_card("b")], C=[other])) == []
    assert similar.similar_subtrees(_files(A=[_card("a"), _card("a"), _card("a")])) == []  # needs two files


def test_near_identical_components_are_reported_as_a_pair():
    body = [_node("div", _node(t, _node("b"))) for t in ("p", "a", "ul", "ol", "em", "h1", "h2")]
    got = similar.similar_components(_files(A=body, B=body + [_node("hr")], C=[_card("c")] * 5))
    assert [(f["file"], f["snippet"]) for f in got] == [("frontend/src/A.svelte", "frontend/src/B.svelte")]


def test_hand_rolled_names_the_component_and_skips_the_component_itself():
    files = _files(**{"routes/x": [_node("div", cls=["sim-empty"]), _node("select"), _node("input[password]")],
                      "lib/EmptyState": [_node("div", cls=["es-empty"])]})
    got = similar.hand_rolled(files, {"EmptyState", "Select"})  # PasswordInput absent: not suggested
    assert sorted(f["snippet"] for f in got) == ["EmptyState: <div.sim-empty>", "Select: <select>"]


def test_every_mapped_component_exists():
    for _, _, comp in similar.HAND_ROLLED:
        assert (ROOT / "frontend" / "src" / "lib" / f"{comp}.svelte").exists(), comp


def test_advisory_only_never_in_the_change_command():
    assert similar.CHECK in scan.CHECKS and similar.CHECK in standing.SEEDS
    assert similar.CHECK not in standing.CHECKS and similar.CHECK not in standing_check.CHECKS


def _hit(snippet, file="frontend/src/a.svelte", line=1):
    return similar._F(file, "hand-rolled", snippet, line, f"{snippet} label")


def test_hand_rolled_ranks_by_component_not_by_local_class_name():
    hits = [_hit("EmptyState: <div.sim-empty>"), _hit("EmptyState: <div.payoff-empty>", "frontend/src/b.svelte"),
            _hit("Select: <select>")]
    line = similar.reuse_section(hits, [hits[1]])[5]
    assert line.startswith("- 2x hand-rolled (NEW): could use EmptyState, in 2 file(s)")
    assert "<div.sim-empty> 1" in line and "<div.payoff-empty> 1" in line


def test_shared_drift_buttons_are_not_counted_as_pills():
    def drift(snippet):
        return {"check": "shared_drift", "rule": "local-btn-pill-badge-class", "snippet": snippet, "n": 1, "file": "a"}

    tail = similar.reuse_section([_hit("Select: <select>"), drift("x-btn"), drift("y-pill"), drift("z-badge")], [])[-1]
    assert "2 for Pill" in tail and "1 for a button style (no component)" in tail


def test_added_checks_match_the_seeded_ids():
    assert set(core.ADDED_CHECKS) == {s for s in standing.SEEDS if "/" not in s}


def test_baselined_backlog_is_not_new_but_stays_ranked_in_the_report():
    debt = [_hit("one"), _hit("two", line=2), _hit("two", "frontend/src/b.svelte")]
    base = core.baseline_from([])
    assert similar.CHECK in standing.seed_baseline(base, debt, {similar.CHECK})
    assert core.diff_baseline(debt, base)[0] == []
    later = debt + [_hit("one", "frontend/src/c.svelte")]
    new = core.diff_baseline(later, base)[0]
    assert [f["file"] for f in new] == ["frontend/src/c.svelte"]

    def tree(snippet, i):
        return similar._F(f"frontend/src/{i}.svelte", "similar-subtree", snippet, 1, f"{snippet} label")

    ranked = [tree("big", i) for i in range(3)] + [tree("small", i) for i in range(2)] + [tree("rare", 0)]
    lines = similar.reuse_section(ranked, [ranked[0]], top=2)
    assert lines[5].startswith("- 3x similar-subtree (NEW): big label") and "small label" in lines[6]
    assert not any("rare" in ln for ln in lines) and similar.reuse_section([], []) == []


def test_a_newly_added_check_is_not_a_regression_against_nights_without_it():
    trend = {"nights": [{"date": f"2027-01-0{i}", "counts": {"ssot": 1}} for i in range(1, 5)]
             + [{"date": "2027-01-05", "counts": {"ssot": 2, similar.CHECK: 150}}]}
    assert core.regressions_vs_median(trend, "2027-01-05") == ["ssot: 2 vs 7-night median 1"]


def test_real_svelte_parser_end_to_end(tmp_path):
    card = "<script>let n = 1;</script>\n<div class='P-card'><h2><span>{n}</span></h2>\n{#if n}<ul>{#each [n] as x}<li><b>{x}</b><i></i></li>{/each}</ul>{/if}</div>\n"
    (tmp_path / "frontend/src/lib").mkdir(parents=True)
    for name in ("A", "B", "C"):
        (tmp_path / f"frontend/src/lib/{name}.svelte").write_text(card.replace("P", name))
    (tmp_path / "frontend/src/lib/Bad.svelte").write_text("<div>")
    subprocess.run(["git", "init", "-q"], cwd=tmp_path, check=True)
    subprocess.run(["git", "add", "-A"], cwd=tmp_path, check=True)
    ctx = scan.Ctx(tmp_path)
    got = similar.check_similar_frontend(ctx)
    if not (shutil.which("node") and (ROOT / "frontend/node_modules/svelte").exists()):
        assert got == [] and "no usable output" in ctx.tool_errors[0]  # reported, never silent
        return
    assert [(f["rule"], f["line"]) for f in got] == [("similar-subtree", 2)] * 3
    assert ctx.tool_errors == ["svelte parse failed: frontend/src/lib/Bad.svelte"]
