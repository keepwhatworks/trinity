"""Past council disagreements, found by topic: what `trust` returns.

One object: a claim the labs split on in a council, with who argued which side and which lab
the chairman picked. `find_disagreements` ranks those claims by the words they share with the
question, with no model and no embedding. Measured 2026-12-22 on 600 lookups over 2,728 real
claims: the right claim came in the first five 22% of the time, against 26% with the embedding
model this replaced. That was with words of three letters or more; shorter ones ("AI", "UI") are searched
since 2026-12-26 and were not in the measurement.

A per-model win rate used to be built on top of this. It was removed 2026-12-22: the label under
it came from a model's reading of later transcripts and agreed with itself at kappa 0.47, under
its 0.6 floor, so it was never allowed to steer anything.
"""
from __future__ import annotations

import json
import math
import re
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any

from .council_schema import is_hindsight_synthesis, normalize_provider_slug
from .state_paths import trinity_home
from .verify_rule import LAB_OF

_STOP = frozenset(
    "the and but for with from this that have has had are was were been being what when where which "
    "who how why you your they them their can will would could should all any some only just also "
    "than then out off now not yet its our use "
    "is it to of in on at by we no or an as be do if so up us my me he am go vs".split())


def lab_of(slug: str) -> str:
    """The lab behind a provider slug, in any of the names councils have recorded."""
    name = normalize_provider_slug((slug or "").strip().lower())
    name = {"gemini": "antigravity", "cowork": "claude"}.get(name, name)
    if name not in LAB_OF:          # a second seat under its own name, `claude-work`, is the same lab
        name = next((w for w in re.split(r"[^a-z]+", name) if w in LAB_OF), name)
    return LAB_OF.get(name, name)


@dataclass
class Disagreement:
    """One claim the labs split on in one council."""
    council_id: str
    at: str
    claim: str
    why_matters: str
    providers_for: list[str]
    providers_against: list[str]
    chairman_winner: str

    @property
    def is_cross_lab(self) -> bool:
        """Both sides are occupied, and it is not one lab arguing with itself. Counting labs on
        the claim is not enough: that admits claims two labs asserted together and nobody argued."""
        f, a = set(self.providers_for), set(self.providers_against)
        return bool(f and a) and f != a


def _labs(slugs: Any) -> list[str]:
    """The labs named on one side; a record whose side is not a list of names has nobody on it."""
    return [lab_of(s) for s in slugs if isinstance(s, str)] if isinstance(slugs, list) else []


def load_disagreements(home: str | None = None) -> list[Disagreement]:
    """Every claim labs split on in a real council, newest first: one Trinity ran, or one whose answers the caller
    brought. A replay the old lens builder saved among them is neither."""
    out: list[Disagreement] = []
    for path in (Path(home or trinity_home()) / "council_outcomes").glob("council_*.json"):
        try:
            rec = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        if not isinstance(rec, dict):
            continue
        label = rec.get("routing_label")
        if not isinstance(label, dict) or is_hindsight_synthesis(rec.get("metadata")):
            continue
        # Only who answered can have argued or won. A record without its answers is taken at its word.
        there = {lab_of(str(m.get("provider") or "")) for m in rec.get("member_results") or []
                 if isinstance(m, dict) and str(m.get("output_text") or "").strip()} if isinstance(
                     rec.get("member_results"), list) else set()
        picked = lab_of(str(rec.get("winner_provider") or label.get("winner") or ""))
        claims = label.get("disagreed_claims")
        for c in claims if isinstance(claims, list) else []:
            if not (isinstance(c, dict) and c.get("claim")):
                continue
            d = Disagreement(
                council_id=str(rec.get("council_run_id") or ""),
                at=str(rec.get("created_at") or ""),
                claim=str(c["claim"]),
                why_matters=str(c.get("why_matters") or ""),
                providers_for=[lab for lab in _labs(c.get("providers_for")) if not there or lab in there],
                providers_against=[lab for lab in _labs(c.get("providers_against")) if not there or lab in there],
                chairman_winner=picked if not there or picked in there else "",
            )
            if d.is_cross_lab:
                out.append(d)
    out.sort(key=lambda d: d.at, reverse=True)
    return out


def _words(text: str) -> set[str]:
    return {w for w in re.findall(r"[^\W_]{2,}", text.lower()) if w not in _STOP}


def find_disagreements(query: str, *, top_k: int = 5, home: str | None = None) -> list[dict]:
    """The past disagreements that share words with `query`, best first, newest first on a tie.
    A word counts for more the fewer claims it appears in. `relevance` is the share of the query's
    weight that was found (0 to 1), and `matched` names the words, so a weak match is visible."""
    rows = [(d, _words(f"{d.claim} {d.why_matters}")) for d in load_disagreements(home)]
    asked = _words(query)
    weight = {w: math.log(1 + len(rows) / n) for w in asked if (n := sum(w in words for _, words in rows))}
    total = sum(weight.values()) + (len(asked) - len(weight)) * math.log(1 + len(rows))
    scored = [(sum(weight[w] for w in hit) / total, sorted(hit), d)
              for d, words in rows if (hit := words & weight.keys())]
    scored.sort(key=lambda row: row[0], reverse=True)
    # Shortened here, after the search: a word beyond the cut could not be found.
    return [{**asdict(d), "claim": d.claim[:500], "why_matters": d.why_matters[:300], "relevance": round(score, 3),
             "matched": hit} for score, hit, d in scored[:max(0, top_k)]]
