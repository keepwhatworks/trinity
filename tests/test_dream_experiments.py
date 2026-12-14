"""The two dream experiments (founder 2026-11-08, amd_0772; council_64595f7d3f08a871): hq_144 counts whether the
memory notes agents loaded were followed by the founder's corrections in the situation they cover (zero calls);
hq_145 tests whether corrections connect across projects by principle rather than topic. Each refuses a
degenerate home, counts absence as absence, and decides from counts it can be handed."""
from __future__ import annotations

import importlib.util
import json
from pathlib import Path

import pytest

EXP = Path(__file__).resolve().parent.parent / "internal" / "experiments"
pytestmark = pytest.mark.skipif(not (EXP / "principle_space.py").exists(), reason="internal/ absent from the export")


def _mod(name):
    spec = importlib.util.spec_from_file_location(name, EXP / f"{name}.py")
    assert spec and spec.loader
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


@pytest.fixture(scope="module")
def mc():
    return _mod("memory_recurrence_census")


@pytest.fixture(scope="module")
def ps():
    return _mod("principle_space")


# ---------------------------------------------------------------- hq_144 census

def _line(f, **o):
    f.write(json.dumps(o) + "\n")


def _tool(ts, name, inp):
    return {"type": "assistant", "timestamp": ts,
            "message": {"content": [{"type": "tool_use", "name": name, "input": inp}]}}


def _world(tmp_path):
    """One project: a note naming `calc.py`, a note with no identifier, and four sessions."""
    root, home = tmp_path / "projects", tmp_path / "home"
    proj = root / "-proj"
    (proj / "memory").mkdir(parents=True)
    note = proj / "memory" / "adds.md"
    note.write_text("---\nname: adds\n---\nAlways keep `calc.py` adding, never subtracting.\n")
    plain = proj / "memory" / "tone.md"
    plain.write_text("---\nname: tone\n---\nBe brief with this founder.\n")
    T = "2099-01-01T00:00:"
    sessions = {}
    # s1: the note is loaded, then calc.py comes up, then the founder corrects -> a candidate
    with (proj / "s1.jsonl").open("w") as f:
        _line(f, type="attachment", timestamp=T + "01Z", attachment={"type": "file", "filename": str(note)})
        _line(f, type="attachment", timestamp=T + "02Z", attachment={"type": "file", "filename": str(plain)})
        _line(f, **_tool(T + "03Z", "Edit", {"file_path": "/repo/calc.py", "old_string": "+", "new_string": "-"}))
    sessions["s1"] = T + "04"
    # s2: calc.py comes up without the note loaded, then a correction -> a corrected control
    with (proj / "s2.jsonl").open("w") as f:
        _line(f, **_tool(T + "05Z", "Read", {"file_path": "/repo/calc.py"}))
    sessions["s2"] = T + "06"
    # s3: the note is rewritten: maintenance, never a unit
    with (proj / "s3.jsonl").open("w") as f:
        _line(f, **_tool(T + "07Z", "Read", {"file_path": str(note)}))
        _line(f, **_tool(T + "08Z", "Edit", {"file_path": str(note), "old_string": "a", "new_string": "b"}))
        _line(f, **_tool(T + "09Z", "Edit", {"file_path": "/repo/calc.py"}))
    sessions["s3"] = T + "10"
    # s4: loaded, the correction comes BEFORE the opportunity -> exposed opportunity, not a candidate
    with (proj / "s4.jsonl").open("w") as f:
        _line(f, type="attachment", timestamp=T + "11Z", attachment={"type": "file", "filename": str(note)})
        _line(f, **_tool(T + "13Z", "Bash", {"command": "pytest calc.py"}))
    sessions["s4"] = T + "12"
    (home / "me").mkdir(parents=True)
    (home / "prompts").mkdir()
    acts = [{"id": f"r{k}", "prompt_id": f"p{k}"} for k in range(4)]
    (home / "me" / "preference_acts_full.jsonl").write_text("".join(json.dumps(a) + "\n" for a in acts))
    nodes = [{"id": f"p{k}", "timestamp": ts + "Z", "source_path": str(proj / f"{s}.jsonl")}
             for k, (s, ts) in enumerate(sessions.items())]
    nodes.append({"id": "p_end", "timestamp": "2099-12-31T00:00:00Z", "source_path": str(proj / "s9.jsonl")})
    acts.append({"id": "r_end", "prompt_id": "p_end"})
    (home / "me" / "preference_acts_full.jsonl").write_text("".join(json.dumps(a) + "\n" for a in acts))
    (home / "prompts" / "prompt_nodes.jsonl").write_text("".join(json.dumps(n) + "\n" for n in nodes))
    return root, home


def test_the_census_counts_each_kind_of_unit(mc, tmp_path):
    """MUTATION: count a maintenance session as a unit, or a correction before the opportunity as a candidate,
    and a count here moves."""
    root, home = _world(tmp_path)
    c = mc.census(root, home)["counts"]
    assert c["notes"] == 2 and c["notes_with_identifiers"] == 1
    assert c["exposed_opportunities"] == 2          # s1 and s4
    assert c["candidates"] == 1                     # s1 only: s4's correction came before calc.py
    assert (c["control_opportunities"], c["control_corrected"]) == (1, 1)   # s2
    assert c["maintenance_sessions"] == 1 and c["notes_repaired"] == 1      # s3
    assert c["exposed_units_without_identifiers"] == 1                       # tone.md in s1
    assert c["eligible_notes"] == 1


def test_the_last_correction_can_be_a_candidate(mc, tmp_path):
    """The window ends AT the last correction, inclusive (Codex's verify read). MUTATION: make the end exclusive
    and the one candidate here, whose correction is the latest, disappears."""
    root, home = _world(tmp_path)
    nodes = [json.loads(x) for x in (home / "prompts" / "prompt_nodes.jsonl").read_text().splitlines()]
    nodes = [n for n in nodes if n["id"] != "p_end"]
    for n in nodes:
        if n["source_path"].endswith("s1.jsonl"):
            n["timestamp"] = "2099-01-01T00:00:59Z"            # s1's correction is now the latest of all
    (home / "prompts" / "prompt_nodes.jsonl").write_text("".join(json.dumps(n) + "\n" for n in nodes))
    assert mc.census(root, home)["counts"]["candidates"] == 1


def test_the_index_line_is_not_exposure(mc, tmp_path):
    """Only the note's body entering the session counts: a session that never loads it is a control, not exposed."""
    root, home = _world(tmp_path)
    units = mc.census(root, home)["units"]
    assert [u["exposed"] for u in units if u["session"] == "s2.jsonl"] == [False]


def test_a_generic_identifier_is_dropped(mc, tmp_path):
    root = tmp_path / "projects"
    mem = root / "-p" / "memory"
    mem.mkdir(parents=True)
    for k in range(5):
        mem.joinpath(f"n{k}.md").write_text(f"see `common.py` and `only_{k}.py`")
    ids = {Path(n["path"]).name: n["ids"] for n in mc.load_notes(root)}
    assert all("common.py" not in v for v in ids.values()) and ids["n0.md"] == {"only_0.py"}


def _units(exposed, candidates, corrected_sessions=None):
    cs = exposed if corrected_sessions is None else corrected_sessions
    return [{"exposed": True, "opportunity": True, "corrected_after": k < candidates, "session_corrected": k < cs}
            for k in range(exposed)]


def test_the_census_verdicts(mc):
    """Decided by verdict_gate on the units; hand-built units top out at SMOKE-OK where real ones CONTINUE."""
    base = {"notes": 500, "sessions_seen": 900, "sessions_with_corrections": 40, "window_end": "2026-08-10",
            "eligible_notes": 250, "repeat_notes": 4}
    d = lambda c, u: mc.decide(c, u, provenance="synthetic")["verdict"]  # noqa: E731
    assert d(base, _units(150, 9)) == "SMOKE-OK"
    assert d(base, _units(150, 5)) == "SMOKE-OK"                 # 5 candidates is at the bar, not under it
    assert d(base, _units(150, 4)) == "KILL"
    assert d({**base, "repeat_notes": 2}, _units(150, 9)) == "KILL"
    assert d({**base, "eligible_notes": 199}, _units(150, 9)) == "INCONCLUSIVE"
    assert d(base, _units(99, 9)) == "INCONCLUSIVE"
    assert d({**base, "sessions_with_corrections": 0}, _units(150, 9)) == "VOID"
    assert d({**base, "sessions_with_corrections": 0}, _units(50, 0)) == "VOID"    # degenerate before underpowered
    # only 3 exposed opportunities could ever be corrected: CONTINUE is unreachable, so VOID, not a design KILL
    assert d(base, _units(150, 3, corrected_sessions=3)) == "VOID"
    assert mc.decide(base, _units(150, 9))["verdict"] == "CONTINUE"   # measured units


def test_an_empty_home_is_void(mc, tmp_path):
    (tmp_path / "projects").mkdir()
    (tmp_path / "home").mkdir()
    res = mc.census(tmp_path / "projects", tmp_path / "home")
    assert mc.decide(res["counts"], res["units"])["verdict"] == "VOID"


# ---------------------------------------------------------------- hq_145 principle space

def _items():
    """Two basins; the `why` vectors share a principle direction across basins that the topic hides: each
    basin's topic leaks into a different principle dimension, so raw similarity pairs by topic leakage."""
    import numpy as np
    rng = np.random.default_rng(0)
    items, why = [], {}
    topic = {"b1": np.array([5.0, 0, 2.0, 0]), "b2": np.array([0, 5.0, 0, 2.0])}
    for k in range(40):
        b = "b1" if k % 2 else "b2"
        principle = np.array([0, 0, 1.0, 0]) if k % 4 < 2 else np.array([0, 0, 0, 1.0])
        iid = f"i{k:02d}"
        why[iid] = list(topic[b] + principle + rng.normal(0, 0.01, 4))
        items.append({"id": iid, "basin": b, "kind": "REFRAME" if k % 3 else "REDIRECT", "ts": f"2026-01-{k + 1:02d}",
                      "raw_emb": list(topic[b] + rng.normal(0, 0.01, 4))})
    return items, why


def test_arms_respect_the_holdout_and_the_basin_rule(ps):
    items, why = _items()
    pool, queries, _ = ps.split(items)
    arms = ps.build_arms(pool, queries, why, n=5)
    basin = {i["id"]: i["basin"] for i in items}
    qids, pids = {i["id"] for i in queries}, {i["id"] for i in pool}
    for arm, pairs in arms.items():
        assert pairs and len(pairs) <= 5 and len({p["q"] for p in pairs}) == len(pairs)
        assert all(p["q"] in qids and p["p"] in pids for p in pairs), arm
        same = [basin[p["q"]] == basin[p["p"]] for p in pairs]
        assert all(same) if arm == "W" else not any(same), arm
    for arm in ("P", "U", "R", "W"):
        scores = [p["score"] for p in arms[arm]]
        assert scores == sorted(scores, reverse=True)


def test_the_principle_space_subtracts_the_topic(ps):
    """With the basin mean removed, a query's nearest other-basin partner shares its principle direction.
    MUTATION: skip the subtraction and P stops beating the topic-dominated raw why space here."""
    items, why = _items()
    pool, queries, _ = ps.split(items)
    arms = ps.build_arms(pool, queries, why, n=8)
    k = {i["id"]: int(i["id"][1:]) for i in items}
    share = lambda pairs: sum((k[p["q"]] % 4 < 2) == (k[p["p"]] % 4 < 2) for p in pairs) / len(pairs)  # noqa: E731
    assert share(arms["P"]) == 1.0
    assert share(arms["U"]) < 0.75, "the fixture must hide the principle from the raw why space"


def test_queries_never_set_a_basin_mean(ps):
    items, why = _items()
    pool, queries, _ = ps.split(items)
    v1 = ps.principle_vectors(pool, pool + queries, why)
    why2 = {**why, queries[0]["id"]: [x * 1000 for x in why[queries[0]["id"]]]}
    v2 = ps.principle_vectors(pool, pool + queries, why2)
    assert all((abs(v1[i["id"]] - v2[i["id"]]) < 1e-12).all() for i in pool)


def test_build_arms_takes_basin_means_from_the_pool_only(ps):
    """A newer correction must not move any other item's place in principle space: the held-out queries never
    set a mean. MUTATION: compute the means over pool and queries in build_arms and the scores move."""
    items, why = _items()
    pool, queries, _ = ps.split(items)
    first = {p["q"]: p["score"] for p in ps.build_arms(pool, queries, why, n=8)["P"]}
    moved = queries[0]["id"]
    why2 = {**why, moved: [x * 1000 + 50 for x in why[moved]]}
    second = {p["q"]: p["score"] for p in ps.build_arms(pool, queries, why2, n=8)["P"]}
    shared = [q for q in first if q in second and q != moved]
    assert shared and all(abs(first[q] - second[q]) < 1e-9 for q in shared)


def _labels(n, adm, novel=None, surface=0):
    novel = adm if novel is None else novel
    out = []
    for j in range(n):
        a = j < adm
        out.append({"same_principle": a or j < adm + surface, "same_surface": (not a) and j < adm + surface,
                    "known": a and j >= novel, "principle": ""})
    return out


def test_the_principle_verdicts(ps):
    """Decided by verdict_gate on P's judged pairs; hand-built labels top out at SMOKE-OK where real ones PASS."""
    good = {"P": _labels(50, 35, novel=20), "U": _labels(50, 20), "R": _labels(50, 8), "W": _labels(50, 10),
            "F": _labels(50, 9), "S": _labels(50, 5)}
    d = lambda lab, agree, parsed, ext: ps.decide(lab, agree, parsed, ext, provenance="synthetic")["verdict"]  # noqa
    assert d(good, 0.9, 0.99, False) == "SMOKE-OK"
    assert ps.decide(good, 0.9, 0.99, False)["verdict"] == "PASS"                    # measured labels
    assert d(good, 0.6, 0.99, False) == "INCONCLUSIVE"                               # judge unreliable
    assert d({**good, "P": _labels(50, 35, novel=5)}, 0.9, 0.99, False) == "INCONCLUSIVE"
    assert d({**good, "P": _labels(50, 10)}, 0.9, 0.99, False) == "KILL"             # ties W
    assert d({**good, "P": _labels(50, 16)}, 0.9, 0.99, True) == "KILL"              # extended
    assert d(good, 0.9, 0.80, False) == "VOID"
    same_topic = {**good, "P": _labels(50, 0, surface=40)}            # same principle but same topic: not admitted
    assert d(same_topic, 0.9, 0.99, False) == "KILL"
    # a control whose pairs share the lesson AND the topic is not admitted either, so P still beats it
    assert d({**good, "W": _labels(50, 0, surface=45)}, 0.9, 0.99, False) == "SMOKE-OK"


def test_the_judge_reply_is_parsed_strictly(ps):
    raw = ('{"k": "aa", "same_principle": true, "same_surface": false, "principle": "x", "known": false}\n'
           '{"k": "zz", "same_principle": true, "same_surface": false}\n'
           '{"k": "bb", "same_principle": "yes", "same_surface": false}\n')
    assert set(ps.parse(raw, {"aa", "bb"})) == {"aa"}


def test_the_known_lists_are_read_from_the_skill(ps):
    titles = ps.known_lists(EXP.parent.parent / ".claude" / "skills" / "council-review-plan" / "SKILL.md")
    assert len(titles) >= 15 and any("degenerate" in t.lower() for t in titles)
