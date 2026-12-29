"""docs/install.sh picks what to install: the release's wheel when it has one (the only artifact
that can carry the telemetry key, which is never in git), else the tag's source tarball; and
TRINITY_CHANNEL reaches `trinity-local install`. Run against stub curl / uv / trinity-local."""
from __future__ import annotations

import json
import pathlib
import subprocess

ROOT = pathlib.Path(__file__).resolve().parent.parent
INSTALL = ROOT / "docs" / "install.sh"
TAGS = json.dumps([{"name": "v1.7.401"}, {"name": "v1.7.400"}], indent=2)
WHEEL = "https://github.com/keepwhatworks/trinity/releases/download/v1.7.401/trinity_local-1.7.401-py3-none-any.whl"


def _run(tmp_path, release: str | None, channel: str | None = None):
    stubs, log = tmp_path / "bin", tmp_path / "log"
    stubs.mkdir()
    rel_file = tmp_path / "release.json"
    if release is not None:
        rel_file.write_text(release)
    (stubs / "curl").write_text(f"""#!/bin/sh
for a in "$@"; do url="$a"; done
case "$url" in
  */tags\\?per_page=100) printf '%s\\n' '{TAGS}' ;;
  */releases/tags/*) [ -f "{rel_file}" ] && cat "{rel_file}" || exit 22 ;;
  *) exit 22 ;;
esac
""")
    (stubs / "uv").write_text(f"""#!/bin/sh
if [ "$1 $2" = "tool dir" ]; then echo "{stubs}"; exit 0; fi
echo "uv $*" >> "{log}"
""")
    (stubs / "trinity-local").write_text(f"""#!/bin/sh
echo "trinity-local $* channel=${{TRINITY_CHANNEL:-}}" >> "{log}"
""")
    for f in stubs.iterdir():
        f.chmod(0o755)
    env = {"PATH": f"{stubs}:/usr/bin:/bin", "HOME": str(tmp_path)}
    if channel:
        env["TRINITY_CHANNEL"] = channel
    r = subprocess.run(["sh", str(INSTALL)], env=env, capture_output=True, text=True, timeout=30)
    assert r.returncode == 0, r.stderr
    return log.read_text().splitlines()


def _installed(lines):
    return [l for l in lines if l.startswith("uv tool install")][0].split()[-1]


def test_the_release_wheel_is_preferred(tmp_path):
    rel = json.dumps({"assets": [{"browser_download_url": WHEEL}]}, indent=2)
    assert _installed(_run(tmp_path, rel)) == WHEEL


def test_a_release_without_a_wheel_installs_the_tarball(tmp_path):
    rel = json.dumps({"assets": []}, indent=2)
    assert _installed(_run(tmp_path, rel)).endswith("/archive/refs/tags/v1.7.401.tar.gz")


def test_a_missing_release_installs_the_tarball(tmp_path):
    assert _installed(_run(tmp_path, None)).endswith("/archive/refs/tags/v1.7.401.tar.gz")


def test_the_channel_reaches_trinity_local_install(tmp_path):
    lines = _run(tmp_path, None, channel="hn")
    assert "trinity-local install channel=hn" in lines



# ---- what it says about PATH (release sweep of 1.8.0, 2026-12-26) -------------------------------

def _fresh(tmp_path, *, path: str, uv_at: str, update_shell: int = 0, **env):
    """No uv yet: curl hands back an installer that puts one at `uv_at`, as astral's does."""
    stubs, uv_dir = tmp_path / "stubs", tmp_path / uv_at
    stubs.mkdir()
    uv = f"""#!/bin/sh
case "$1 $2" in
  "tool dir") echo "{uv_dir}" ;;
  "tool update-shell") exit {update_shell} ;;
  "tool install") printf '#!/bin/sh\\necho ran the new one\\n' > "{uv_dir}/trinity-local"; chmod +x "{uv_dir}/trinity-local" ;;
esac
"""
    (tmp_path / "uv.txt").write_text(uv)
    (stubs / "curl").write_text(f"""#!/bin/sh
echo 'mkdir -p "{uv_dir}"; cp "{tmp_path}/uv.txt" "{uv_dir}/uv"; chmod +x "{uv_dir}/uv"'
""")
    (stubs / "curl").chmod(0o755)
    return subprocess.run(["sh", str(INSTALL)], capture_output=True, text=True, timeout=30,
                          env={"PATH": f"{path.format(t=tmp_path)}:{stubs}:/usr/bin:/bin".lstrip(":"), "HOME": str(tmp_path),
                               "TRINITY_SOURCE": "x", **{k: v.format(t=tmp_path) for k, v in env.items()}})


def test_a_terminal_that_cannot_find_it_is_told_to_open_a_new_one(tmp_path):
    """The script had put ~/.local/bin on its own PATH by then, found it there and said nothing."""
    r = _fresh(tmp_path, path="", uv_at=".local/bin")
    assert r.returncode == 0 and "open a new terminal" in r.stdout and "ran the new one" in r.stdout, r.stderr


def test_a_terminal_that_finds_it_is_told_nothing(tmp_path):
    r = _fresh(tmp_path, path="{t}/.local/bin", uv_at=".local/bin")
    assert r.returncode == 0 and "terminal" not in r.stdout and "another" not in r.stdout, r.stdout


def test_a_new_terminal_is_not_promised_to_help_when_uv_could_not_set_it_up(tmp_path):
    r = _fresh(tmp_path, path="", uv_at=".local/bin", update_shell=1)
    assert r.returncode == 0 and "new terminal" not in r.stdout
    assert f'export PATH="{tmp_path}/.local/bin:$PATH"' in r.stdout


def test_uv_is_found_where_its_installer_was_told_to_put_it(tmp_path):
    for n, var in enumerate(("XDG_BIN_HOME", "UV_INSTALL_DIR")):
        home = tmp_path / str(n)
        home.mkdir()
        r = _fresh(home, path="", uv_at="elsewhere", **{var: "{t}/elsewhere"})
        assert r.returncode == 0 and "ran the new one" in r.stdout, (var, r.stderr)


def test_an_older_one_earlier_on_the_path_is_named(tmp_path):
    (tmp_path / "old").mkdir()
    (tmp_path / "old" / "trinity-local").write_text("#!/bin/sh\n")
    (tmp_path / "old" / "trinity-local").chmod(0o755)
    r = _fresh(tmp_path, path="{t}/old:{t}/.local/bin", uv_at=".local/bin")
    assert r.returncode == 0 and f"comes first on your PATH: {tmp_path}/old/trinity-local" in r.stdout and "ran the new one" in r.stdout
