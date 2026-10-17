"""Behaviour when Brain runs from a PyInstaller bundle (sys.frozen), where `python -m brain` does not exist."""
import json
import subprocess
import sys
import tomllib
from pathlib import Path

import pytest

from brain import cli, integrate, paths, stores
from brain.errors import UserError
from brain.server import Router
from brain.vectors import LanceVectorStore

from sample_project import build as build_sample

ROOT = Path(__file__).parent.parent


@pytest.fixture
def bundle(tmp_path, monkeypatch):
    """A fake install folder with both executables, as the installer lays them out."""
    folder = tmp_path / "Project Brain"
    folder.mkdir()
    for name in ("brain.exe", "ProjectBrain.exe"):
        (folder / name).write_bytes(b"MZ")
    monkeypatch.setattr(sys, "frozen", True, raising=False)
    monkeypatch.setattr(sys, "executable", str(folder / "ProjectBrain.exe"))  # the windowed app is what is running
    return folder


def jread(p):
    return json.loads(Path(p).read_text(encoding="utf-8"))


def test_not_frozen_everything_still_uses_python_dash_m(monkeypatch):
    monkeypatch.delattr(sys, "frozen", raising=False)
    assert not paths.is_frozen()
    assert paths.brain_command() == [sys.executable, "-m", "brain"]


def test_frozen_uses_the_sibling_brain_exe_from_either_executable(bundle, monkeypatch):
    assert paths.is_frozen() and paths.brain_command() == [str(bundle / "brain.exe")]
    monkeypatch.setattr(sys, "executable", str(bundle / "brain.exe"))
    assert paths.brain_command() == [str(bundle / "brain.exe")]


def test_frozen_without_a_brain_exe_is_a_clear_error(bundle):
    (bundle / "brain.exe").unlink()
    with pytest.raises(UserError, match="brain.exe"):
        paths.brain_command()


def test_integrate_writes_the_bundled_exe_not_python_dash_m(bundle, home, tmp_path, monkeypatch):
    shop = build_sample(tmp_path / "shop")
    monkeypatch.chdir(tmp_path / "shop")
    assert cli.main(["integrate", "claude-code", "--yes"]) == 0
    entry = jread(tmp_path / "shop" / ".mcp.json")["mcpServers"]["brain"]
    assert entry["command"] == str(bundle / "brain.exe") and entry["args"] == ["mcp", "--source", "claude-code"]
    hooks = jread(tmp_path / "shop" / ".claude" / "settings.local.json")["hooks"]
    handler = hooks["SessionStart"][0]["hooks"][0]
    assert handler["command"] == str(bundle / "brain.exe") and handler["args"] == ["hook", "session-start"]
    shop.close()


def test_integrate_twice_changes_nothing_and_a_moved_install_replaces_not_duplicates(bundle, home, tmp_path, monkeypatch, capsys):
    build_sample(tmp_path / "shop").close()
    monkeypatch.chdir(tmp_path / "shop")
    cli.main(["integrate", "claude-code", "--yes"])
    cli.main(["integrate", "cursor", "--with-hooks", "--yes"])
    capsys.readouterr()
    assert cli.main(["integrate", "claude-code", "--yes"]) == 0 and "already up to date" in capsys.readouterr().out
    # the app is reinstalled somewhere else: re-running integrate repoints the config, with no leftovers
    moved = tmp_path / "Elsewhere"
    moved.mkdir()
    for name in ("brain.exe", "ProjectBrain.exe"):
        (moved / name).write_bytes(b"MZ")
    monkeypatch.setattr(sys, "executable", str(moved / "ProjectBrain.exe"))
    assert cli.main(["integrate", "claude-code", "--yes"]) == 0
    assert cli.main(["integrate", "cursor", "--with-hooks", "--yes"]) == 0
    settings = jread(tmp_path / "shop" / ".claude" / "settings.local.json")["hooks"]
    for event in ("SessionStart", "PreToolUse", "SessionEnd"):
        commands = [h["command"] for g in settings[event] for h in g["hooks"]]
        assert commands == [str(moved / "brain.exe")], (event, commands)
    cursor = jread(tmp_path / "shop" / ".cursor" / "hooks.json")["hooks"]["sessionStart"]
    assert len(cursor) == 1 and str(moved) in cursor[0]["command"]
    assert jread(tmp_path / "shop" / ".mcp.json")["mcpServers"]["brain"]["command"] == str(moved / "brain.exe")


def test_the_servers_background_maintenance_runs_the_bundled_exe(bundle, home, tmp_path, monkeypatch):
    shop = build_sample(tmp_path / "shop")
    monkeypatch.chdir(tmp_path / "shop")
    seen = []
    monkeypatch.setattr(subprocess, "run", lambda cmd, **kw: seen.append(cmd) or subprocess.CompletedProcess(cmd, 0, b"", b""))
    router = Router()
    router.soon_at = 0
    assert router.run_due_maintenance(now=10) is True
    assert seen == [[str(bundle / "brain.exe"), "maintain", "--project-id", shop.id]]
    shop.close()


def test_static_files_are_found_in_a_bundle(tmp_path):
    from brain import viewer

    inside = tmp_path / "_internal"
    (inside / "brain" / "viewer_static").mkdir(parents=True)
    (inside / "brain" / "viewer_static" / "index.html").write_text("x", encoding="utf-8")
    assert viewer.resolve_static_dir(tmp_path / "nowhere", str(inside)) == inside / "brain" / "viewer_static"
    assert viewer.resolve_static_dir(ROOT / "src" / "brain", None) == ROOT / "src" / "brain" / "viewer_static"


# ---- LanceDB is optional so the bundle stays small --------------------------------------------------------------------
def test_lancedb_is_an_extra_not_a_core_dependency():
    meta = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))["project"]
    assert not any(d.startswith("lancedb") for d in meta["dependencies"])
    assert any(d.startswith("lancedb") for d in meta["optional-dependencies"]["lance"])
    assert any(d.startswith("lancedb") for d in meta["optional-dependencies"]["dev"])  # the tests still cover that backend


def test_a_lance_project_without_lancedb_says_how_to_move_on(tmp_path, monkeypatch):
    monkeypatch.setitem(sys.modules, "lancedb", None)  # import lancedb now fails
    with pytest.raises(UserError, match="sqlite-vec"):
        LanceVectorStore(tmp_path / "vectors", 8)


def test_the_default_backend_needs_no_lancedb(make_project, work, monkeypatch):
    monkeypatch.setitem(sys.modules, "lancedb", None)
    monkeypatch.setitem(sys.modules, "pyarrow", None)
    p = make_project(work)
    if stores.default_vector_kind() != "sqlite-vec":
        pytest.skip("sqlite-vec is not available on this Python")
    from test_mcp import mk
    p.add_node(mk("Decision", "Use idempotency keys", "Payments carry idempotency keys.", choice="k", reason="r"))
    assert p.search_vectors("idempotency keys", 3)
