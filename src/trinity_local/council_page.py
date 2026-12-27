"""The one page a council leaves behind: a static HTML file, no script, nothing loaded from anywhere."""
from __future__ import annotations

import html
import sys
from pathlib import Path

from .council_schema import CouncilOutcome, PromptBundle, normalize_provider_slug, provider_model_brand
from .council_status import _strip_routing_fence
from .markdown_utils import render_markdown
from .state_paths import review_pages_dir
from .utils import atomic_write_text

_CSS = """
body{margin:0;background:#eaecef;color:#2f363c;font:16px/1.6 "Hanken Grotesk",system-ui,sans-serif}
main{max-width:860px;margin:0 auto;padding:32px 20px 64px;overflow-wrap:anywhere}
h1{font-size:26px;line-height:1.3;margin:0 0 8px}h2{font-size:19px;margin:32px 0 8px}
section,details{background:#fafbfc;border:1px solid #dde1e6;border-radius:12px;padding:16px 20px;margin:12px 0}
.meta{color:#5b646b;font-size:14px}.lost{border-color:#bd9658;color:#79591b}
summary{cursor:pointer;font-weight:600}a{color:#34666b}
pre{overflow-x:auto;background:#f1f3f6;padding:12px;border-radius:8px}code{font-size:14px}
table{display:block;overflow-x:auto;border-collapse:collapse}th,td{border:1px solid #dde1e6;padding:6px 10px;text-align:left}
"""


def _names(slugs) -> str:
    return ", ".join(provider_model_brand(s) for s in slugs or [] if isinstance(s, str)) or "no one"


def _split(claim: dict) -> str:
    """One disagreed claim: who holds which side, why it matters, and how it was or could be settled."""
    check = claim.get("check") if isinstance(claim.get("check"), dict) else {}
    lines = [f"**{claim.get('claim', '')}**", "",
             f"- For: {_names(claim.get('providers_for'))}. Against: {_names(claim.get('providers_against'))}."]
    for title, value in (("Why it matters", claim.get("why_matters")), ("Resolution", claim.get("resolution")),
                         ("Check", check.get("procedure")), ("Decided by", check.get("decision_rule"))):
        if value:
            lines.append(f"- {title}: {' '.join(str(value).split())}")
    return "\n".join(lines)


def first_check_lines(first: dict | None, *, markdown: bool = False) -> list[str]:
    """The one cheap look a council names, for the page and the terminal. Each part stays on its own line. The
    command stays exactly as it was checked: two spaces inside its quotes are part of what it looks for."""
    first = first if isinstance(first, dict) else {}
    said = {k: " ".join(str(v).split()) for k, v in first.items() if k != "command" and v}
    if first.get("command"):
        said["command"] = f"`{first['command']}`" if markdown else str(first["command"])
    return [f"- {title}: {said[key]}" for title, key in
            (("Look at", "look_at"), ("Run", "command"), ("Go on if", "go_on_if"), ("Otherwise", "otherwise")) if key in said]


def render_council_page(task: str, outcome: CouncilOutcome) -> str:
    label = outcome.routing_label
    task = (task or "").strip() or outcome.council_run_id
    title = task.splitlines()[0][:140]
    labs = {normalize_provider_slug(m.provider) for m in outcome.member_results if (m.output_text or "").strip()}
    out: list[str] = []

    def section(name: str, markdown: str | None, cls: str = "") -> None:
        if markdown and markdown.strip():
            out.append(f'<h2>{name}</h2>\n<section{cls}>{render_markdown(markdown)}</section>')

    from .council_runner import _failure_detail
    lost = [f for f in (outcome.metadata or {}).get("member_failures") or [] if isinstance(f, dict)]
    if lost:
        section("Not every lab answered", "\n".join(
            f"- {provider_model_brand(f.get('provider') or '')}: {_failure_detail(f)}" for f in lost), ' class="lost"')
    if label:
        section("Decision", label.decision)
        section("What would change it", label.flip_condition)
        section("Look at this first", "\n".join(first_check_lines(label.first_check, markdown=True)))
        section("Where they agree", "\n".join(f"- {c}" for c in label.agreed_claims))
        section("Where they split", "\n\n".join(
            _split(d) if isinstance(d, dict) else f"- {d}" for d in label.disagreed_claims))
    chair = provider_model_brand(outcome.primary_provider)
    section(f"The chairman's reading ({html.escape(chair)})",
            _strip_routing_fence(outcome.synthesis_output or "") if label else outcome.synthesis_output or "")
    # A preference among answers needs two labs: one lab's answer was not preferred over anything.
    if outcome.winner_provider and len(labs) > 1:
        out.append(f'<p class="meta">The chairman found {html.escape(provider_model_brand(outcome.winner_provider))}'
                   "'s answer strongest.</p>")
    out.append("<h2>The answers</h2>")
    for m in outcome.member_results:
        name = provider_model_brand(m.provider) + (f" ({m.model})" if m.model else "")
        out.append(f"<details><summary>{html.escape(name)}</summary>{render_markdown(m.output_text)}</details>")
    question = f"<details><summary>The whole question</summary>{render_markdown(task)}</details>" if task != title else ""
    return ('<!doctype html>\n<html lang="en"><head><meta charset="utf-8">'
            '<meta name="viewport" content="width=device-width,initial-scale=1">'
            "<meta http-equiv=\"Content-Security-Policy\" content=\"default-src 'none'; style-src 'unsafe-inline'\">"
            f"<title>{html.escape(title)}</title><style>{_CSS}</style></head>\n<body><main>\n<h1>{html.escape(title)}</h1>\n"
            f'<p class="meta">Council of {html.escape(_names(sorted(labs)))}, {html.escape(outcome.created_at[:10])}. '
            f"{html.escape(outcome.council_run_id)}</p>\n{question}\n" + "\n".join(out) + "\n</main></body></html>\n")


def write_council_page(bundle: PromptBundle, outcome: CouncilOutcome) -> Path | None:
    """None when the page could not be written: the answers are already saved, and a page must
    never be what fails a council the user paid for."""
    try:
        path = review_pages_dir() / f"{outcome.council_run_id}.html"
        atomic_write_text(path, render_council_page(bundle.task_text, outcome))
    except Exception as exc:  # noqa: BLE001
        print(f"trinity: could not write the council's page ({type(exc).__name__})", file=sys.stderr)
        return None
    return path
