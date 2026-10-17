"""P1 tests beyond the hard rules: tokens, redaction, markers, supersession, lifecycle."""
import os
import shutil
import sys

import pytest

from brain import cli
from brain.errors import SecretRejected
from brain.marker import find_marker
from brain.models import Edge, Node, new_id
from brain.project import Project
from brain.redact import redact
from brain.tokens import count_tokens, truncate_to_tokens

from conftest import decision


# tokens -----------------------------------------------------------------------
def test_token_counter_is_chars_over_four():
    assert count_tokens("") == 0
    assert count_tokens("abcd") == 1
    assert count_tokens("abcde") == 2


def test_truncate_respects_cap():
    text, cut = truncate_to_tokens("x" * 100, 10)
    assert cut and count_tokens(text) <= 10
    text, cut = truncate_to_tokens("short", 10)
    assert not cut and text == "short"


# redaction --------------------------------------------------------------------
FAKE_AWS = "AKIA" + "IOSFODNN7EXAMPLE"
FAKE_GH = "ghp_" + "a1B2c3D4e5F6g7H8i9J0k1L2m3N4o5P6q7R8"


def test_redaction_masks_common_secrets():
    text = f"key {FAKE_AWS} and {FAKE_GH} and password=hunter2hunter2 ok"
    clean, removed = redact(text)
    assert FAKE_AWS not in clean and FAKE_GH not in clean and "hunter2" not in clean
    assert "[redacted]" in clean and removed > 0


def test_secrets_never_reach_the_store(make_project, work):
    p = make_project(work)
    n = decision(summary=f"Deploy uses {FAKE_AWS} for upload.")
    n.body = ("The release pipeline uploads build artifacts to object storage after every tagged "
              f"release, authenticating with the service account. token={FAKE_GH}")
    p.add_node(n)
    md = (p.dir / "notes" / "decision" / f"{n.id}.md").read_text(encoding="utf-8")
    assert FAKE_AWS not in md and FAKE_GH not in md
    assert FAKE_AWS not in p.get_node(n.id).summary


def test_mostly_secret_note_is_rejected(make_project, work):
    p = make_project(work)
    n = decision(title="creds", summary=FAKE_GH)
    n.body = ""
    with pytest.raises(SecretRejected):
        p.add_node(n)


# supersession -------------------------------------------------------------------
def test_supersession_hides_old_node_by_default(make_project, work):
    p = make_project(work)
    old = decision("Use SQLite", "SQLite for storage.")
    p.add_node(old)
    new = decision("Use Postgres", "Postgres for storage.")
    p.supersede(old.id, new)
    current = {n.id for n in p.list_nodes()}
    assert current == {new.id}
    assert {n.id for n in p.list_nodes(include_history=True)} == {old.id, new.id}
    assert p.get_node(old.id).superseded_by == new.id
    assert p.get_node(old.id).valid_until
    assert old.id not in {n.id for n, _ in p.search_vectors("sqlite storage", 10)}
    assert old.id in {n.id for n, _ in p.search_vectors("sqlite storage", 10, include_history=True)}


# atomic writes ---------------------------------------------------------------------
def test_no_temp_files_left_behind(make_project, work):
    p = make_project(work)
    p.add_node(decision())
    assert [f for f in p.dir.rglob("*.tmp")] == []


# marker resolution (PRD section 5) ------------------------------------------------------
def test_marker_missing_means_untracked(work):
    assert find_marker(work) is None


def test_nearest_marker_wins_for_monorepo(make_project, tmp_path):
    root = tmp_path / "mono"
    sub = root / "packages" / "web"
    sub.mkdir(parents=True)
    make_project(root, "root")
    make_project(sub, "web")
    deep = sub / "src"
    deep.mkdir()
    assert Project.open_from_cwd(deep).name == "web"
    assert Project.open_from_cwd(root).name == "root"


def test_moved_folder_keeps_working(make_project, tmp_path):
    src = tmp_path / "old"
    src.mkdir()
    p = make_project(src, "movable")
    n = decision()
    p.add_node(n)
    dst = tmp_path / "new-place"
    shutil.move(str(src), str(dst))
    q = Project.open_from_cwd(dst)
    assert q.id == p.id and q.get_node(n.id) is not None
    q.close()


def test_copied_folder_asks_instead_of_guessing(home, make_project, tmp_path, monkeypatch):
    src = tmp_path / "orig"
    src.mkdir()
    make_project(src, "orig")
    dup = tmp_path / "copy"
    shutil.copytree(src, dup)
    monkeypatch.chdir(dup)
    # no flag + --yes: must refuse to guess (R6)
    assert cli.main(["init", "--yes"]) == 1
    # explicit choice: a new project gets a new id
    assert cli.main(["init", "--yes", "--new", "--name", "copy"]) == 0
    assert Project.open_from_cwd(dup).name == "copy"
    assert Project.open_from_cwd(src).name == "orig"


def test_same_remote_or_path_is_a_question_not_an_attach(home, make_project, tmp_path, monkeypatch):
    folder = tmp_path / "proj"
    folder.mkdir()
    make_project(folder, "proj")
    (folder / ".brain" / "project.toml").unlink()  # marker lost, registry remembers the path
    monkeypatch.chdir(folder)
    assert cli.main(["init", "--yes", "--name", "proj2"]) == 1  # ambiguity, refuses silently attaching
    assert find_marker(folder) is None
    assert cli.main(["init", "--yes", "--link"]) == 0
    assert Project.open_from_cwd(folder).name == "proj"


# lifecycle via CLI -----------------------------------------------------------------------
def test_create_list_forget_from_cli(home, work, monkeypatch, capsys):
    monkeypatch.chdir(work)
    assert cli.main(["init", "--yes", "--name", "alpha"]) == 0
    capsys.readouterr()
    assert cli.main(["list", "--json"]) == 0
    assert '"alpha"' in capsys.readouterr().out
    pid = Project.open_from_cwd(work)
    pid_dir = pid.dir
    pid.close()
    assert pid_dir.exists()
    assert cli.main(["forget", "alpha", "--yes"]) == 0
    assert not pid_dir.exists()
    assert not (work / ".brain" / "project.toml").exists()
    capsys.readouterr()
    cli.main(["list", "--json"])
    assert "alpha" not in capsys.readouterr().out


def test_forget_requires_typed_name(home, work, monkeypatch):
    monkeypatch.chdir(work)
    cli.main(["init", "--yes", "--name", "alpha"])
    monkeypatch.setattr("builtins.input", lambda *_: "wrong")
    assert cli.main(["forget", "alpha"]) == 1
    assert (work / ".brain" / "project.toml").exists()


def test_pause_resume_mode(home, work, monkeypatch):
    monkeypatch.chdir(work)
    cli.main(["init", "--yes", "--name", "alpha"])
    p = Project.open_from_cwd(work)
    p.set_state("active")
    p.close()
    assert cli.main(["pause"]) == 0
    assert cli.main(["resume"]) == 0
    assert cli.main(["mode", "auto"]) == 0
    p = Project.open_from_cwd(work)
    assert p.mode == "auto"
    p.close()


def test_ignore_marks_folder(home, work, monkeypatch):
    monkeypatch.chdir(work)
    assert cli.main(["ignore"]) == 0
    assert (work / ".brain" / "ignore").exists()


@pytest.mark.skipif(sys.platform == "win32", reason="POSIX permission bits")
def test_store_is_owner_only(home, work, make_project):
    make_project(work)
    assert (home.stat().st_mode & 0o077) == 0
