"""`render_docs --check` must OBSERVE drift, not repair it. Until 2026-07-31 it rewrote every drifted doc and then
reported the drift it had just erased, so a second --check passed."""
from __future__ import annotations

import json
import sys

import pytest


@pytest.fixture
def isolated_render(render_docs_module, tmp_path, monkeypatch):
    """main() against ONE throwaway doc, never the repo's docs."""
    mod = render_docs_module
    monkeypatch.setattr(mod, "CANONICAL", {"version": mod.canonical_version})
    doc = tmp_path / "doc.md"
    monkeypatch.setattr(mod, "docs_with_placeholders", lambda: [doc])
    return mod, doc


def _run(mod, monkeypatch, *argv) -> int:
    monkeypatch.setattr(sys, "argv", ["render_docs.py", *argv])
    return mod.main()


class TestCheckIsReadOnly:
    def test_render_file_write_false_reports_drift_without_writing(
        self, render_docs_module, tmp_path
    ):
        doc = tmp_path / "doc.md"
        original = "v <!-- canonical:version -->0.0.0-stale<!-- /canonical -->\n"
        doc.write_text(original, encoding="utf-8")

        changed, count = render_docs_module.render_file(
            doc, {"version": "9.9.9"}, write=False
        )

        assert changed is True, "drift must still be REPORTED in read-only mode"
        assert count == 1
        assert doc.read_text(encoding="utf-8") == original, (
            "--check rewrote the file it was checking; the next --check would "
            "pass and the drift would never be reported again"
        )

    def test_render_file_write_true_still_writes(
        self, render_docs_module, tmp_path
    ):
        """The read-only mode must be opt-in, not a silent no-op renderer."""
        doc = tmp_path / "doc.md"
        doc.write_text(
            "v <!-- canonical:version -->0.0.0-stale<!-- /canonical -->\n",
            encoding="utf-8",
        )

        changed, _ = render_docs_module.render_file(doc, {"version": "9.9.9"})

        assert changed is True
        assert "9.9.9" in doc.read_text(encoding="utf-8")

    def test_check_mode_leaves_a_drifted_doc_untouched(
        self, isolated_render, monkeypatch
    ):
        """End-to-end through main(): --check on a drifted doc must report
        exit 1 AND leave the bytes alone."""
        mod, doc = isolated_render
        original = "v <!-- canonical:version -->0.0.0-stale<!-- /canonical -->\n"
        doc.write_text(original, encoding="utf-8")

        rc = _run(mod, monkeypatch, "--check")

        assert rc == 1, "drift in a computable placeholder must fail --check"
        assert doc.read_text(encoding="utf-8") == original


def test_a_checkout_under_a_build_directory_still_finds_its_docs(render_docs_module, tmp_path, monkeypatch):
    """The skip list matched "build/" anywhere in the ABSOLUTE path, so a worktree named `build`
    rendered nothing and `--check` passed over zero docs (2026-10-18). Skips are relative now."""
    repo = tmp_path / "worktrees" / "build"
    (repo / "docs").mkdir(parents=True)
    (repo / "build" / "lib").mkdir(parents=True)
    (repo / "AGENTS.md").write_text("<!-- canonical:x -->1<!-- /canonical -->")
    (repo / "docs" / "page.html").write_text("<!-- canonical:x -->1<!-- /canonical -->")
    (repo / "build" / "lib" / "copy.md").write_text("<!-- canonical:x -->1<!-- /canonical -->")
    monkeypatch.setattr(render_docs_module, "REPO", repo)
    found = {p.relative_to(repo).as_posix() for p in render_docs_module.docs_with_placeholders()}
    assert found == {"AGENTS.md", "docs/page.html"}, found


def test_plugin_versions_follow_the_release_version(render_docs_module, tmp_path, monkeypatch):
    """JSON manifests cannot hold a canonical placeholder, so render_docs writes the
    version into them: --check reports drift without writing, a render fixes it, and the
    marketplace's own version is left alone."""
    plugin = tmp_path / "plugin.json"
    market = tmp_path / "marketplace.json"
    plugin.write_text(json.dumps({"name": "trinity-local", "version": "1.0.1"}, indent=2) + "\n")
    market.write_text(json.dumps({"version": "1.0.0", "plugins": [
        {"name": "trinity-local", "version": "1.0.1"}, {"name": "other", "version": "3"}]}, indent=2) + "\n")
    monkeypatch.setattr(render_docs_module, "PLUGIN_JSON", plugin)
    monkeypatch.setattr(render_docs_module, "MARKETPLACE_JSON", market)
    before = (plugin.read_text(), market.read_text())

    assert render_docs_module.render_plugin_versions("2.0.0", write=False) == [plugin, market]
    assert (plugin.read_text(), market.read_text()) == before
    assert render_docs_module.render_plugin_versions("2.0.0", write=True) == [plugin, market]
    m = json.loads(market.read_text())
    assert json.loads(plugin.read_text())["version"] == "2.0.0"
    assert m["version"] == "1.0.0" and [e["version"] for e in m["plugins"]] == ["2.0.0", "3"]
    assert render_docs_module.render_plugin_versions("2.0.0", write=False) == []
