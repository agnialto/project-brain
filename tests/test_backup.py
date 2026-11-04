"""Weekly backups, restore, and adding extra folders to an existing project."""
import json
import shutil
import zipfile
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

from brain import backup, cli, projects
from brain.errors import UserError
from brain.marker import marker_in
from brain.project import Project
from brain.registry import Registry
from brain_app.api import AppApi

from repos import make_repo
from sample_project import build as build_sample

NOW = datetime(2026, 10, 24, 12, 0, tzinfo=timezone.utc)


def titles(project):
    return sorted(n.title for n in project.list_nodes())


# ---- backups ------------------------------------------------------------------------------------------------------------------------
def test_a_backup_holds_every_project_and_a_manifest(home, tmp_path):
    p = build_sample(tmp_path / "shop")
    path = backup.create(home, NOW)
    assert path.parent == home / "backups" and path.name.startswith("brain-backup-20261024-120000")
    with zipfile.ZipFile(path) as z:
        names = z.namelist()
        assert "manifest.json" in names and "registry.db" in names
        assert any(n == f"projects/{p.id}/graph.sqlite" for n in names)
        assert not any(n.startswith("backups/") for n in names)  # a backup never contains backups
        manifest = json.loads(z.read("manifest.json"))
    assert [x["id"] for x in manifest["projects"]] == [p.id]


def test_nothing_to_back_up_before_the_first_project(home):
    assert backup.is_due(home, NOW) is False
    with pytest.raises(UserError):
        backup.create(home, NOW)


def test_a_backup_is_due_after_a_week_and_old_ones_are_pruned(home, tmp_path):
    build_sample(tmp_path / "shop")
    assert backup.is_due(home, NOW) is True
    first = backup.create(home, NOW)
    assert backup.is_due(home, NOW + timedelta(days=6)) is False
    assert backup.run_if_due(home, NOW + timedelta(days=6)) is None
    assert backup.is_due(home, NOW + timedelta(days=7)) is True
    later = backup.run_if_due(home, NOW + timedelta(days=7))
    assert later and later != first
    for i in range(2, 12):
        backup.create(home, NOW + timedelta(days=7 * i))
    assert len(backup.list_backups(home)) == backup.KEEP


def test_restore_brings_back_a_forgotten_project_with_its_notes(home, tmp_path):
    p = build_sample(tmp_path / "shop")
    expected, pid, folder = titles(p), p.id, p.folder
    archive = backup.create(home, NOW)
    p.forget(Registry.open(home))
    assert not (home / "projects" / pid).exists()
    out = backup.restore(archive, home)
    assert out["restored"] == [pid] and not out["skipped"]
    reg = Registry.open(home)
    row = reg.get(pid)
    reg.close()
    assert row and row["name"] == "sample-shop"
    marker_in(folder).parent.mkdir(exist_ok=True)
    again = Project(home, pid, None)
    assert titles(again) == expected
    again.close()


def test_restore_skips_existing_projects_unless_told_to_replace(home, tmp_path):
    p = build_sample(tmp_path / "shop")
    archive = backup.create(home, NOW)
    pid = p.id
    p.close()
    assert backup.restore(archive, home)["skipped"] == [pid]
    live = Project(home, pid, None)
    from brain.models import Node, new_id
    live.add_node(Node(id=new_id("Task"), type="Task", title="Added after the backup", summary="x", status="confirmed", extra={"state": "todo"}))
    live.close()
    out = backup.restore(archive, home, replace=True)
    assert out["replaced"] == [pid] and out["safety_backup"]
    after = Project(home, pid, None)
    assert "Added after the backup" not in titles(after)
    after.close()
    saved = backup.resolve(out["safety_backup"], home)
    with zipfile.ZipFile(saved) as z:
        assert any(n.startswith(f"projects/{pid}/") for n in z.namelist())


def test_a_backup_with_an_unsafe_path_is_refused(home, tmp_path):
    build_sample(tmp_path / "shop")
    evil = backup.backups_dir(home) / "brain-backup-evil.zip"
    backup.backups_dir(home).mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(evil, "w") as z:
        z.writestr("manifest.json", json.dumps({"projects": [{"id": "x", "name": "x"}]}))
        z.writestr("../escape.txt", "no")
    with pytest.raises(UserError):
        backup.restore(evil, home)
    assert not (home.parent / "escape.txt").exists()


def test_a_damaged_backup_is_listed_not_hidden(home, tmp_path):
    build_sample(tmp_path / "shop")
    backup.backups_dir(home).mkdir(parents=True, exist_ok=True)
    (backup.backups_dir(home) / "brain-backup-broken.zip").write_bytes(b"not a zip")
    assert [b["ok"] for b in backup.list_backups(home)] == [False]
    with pytest.raises(UserError):
        backup.restore("brain-backup-broken.zip", home)


def test_backup_commands(home, tmp_path, capsys):
    build_sample(tmp_path / "shop")
    assert cli.main(["backup", "--if-due"]) == 0 and "Backed up to" in capsys.readouterr().out
    assert cli.main(["backup", "--if-due"]) == 0 and "No backup is due" in capsys.readouterr().out
    assert cli.main(["backups"]) == 0 and "sample-shop" in capsys.readouterr().out
    shutil.rmtree(home / "projects")
    assert cli.main(["restore", "latest"]) == 0 and "Restored: sample-shop" in capsys.readouterr().out


def test_the_bridge_lists_backs_up_and_restores(home, tmp_path):
    api = AppApi()
    p = build_sample(tmp_path / "shop")
    pid = p.id
    p.close()
    assert api.backup_list()["due"] is True
    name = api.backup_now()["name"]
    listed = api.backup_list()
    assert listed["due"] is False and [b["name"] for b in listed["backups"]] == [name]
    assert api.backup_restore(name)["skipped"] == [pid]
    assert api.backup_restore("../x.zip")["ok"] is False
    json.dumps(listed)


# ---- extra folders -------------------------------------------------------------------------------------------------------------------
def test_an_extra_folder_joins_the_project(home, tmp_path):
    p = build_sample(tmp_path / "shop")
    extra = make_repo(tmp_path / "admin-panel")
    before = len(p.list_nodes())
    out = projects.add_folder(p, extra)
    assert out["scanned"] and out["notes_added"] >= 1 and len(p.list_nodes()) == before + out["notes_added"]
    assert marker_in(extra).is_file()
    reg = Registry.open(home)
    assert len(reg.get(p.id)["paths"]) == 2
    reg.close()
    scanned = [n for n in p.list_nodes() if n.status == "scanned" and any(r["path"].startswith("admin-panel/") for r in n.source_refs)]
    assert scanned
    with pytest.raises(UserError):
        projects.add_folder(p, extra)  # twice is refused, not duplicated
    p.close()


def test_an_extra_folder_can_be_linked_without_scanning(home, tmp_path):
    p = build_sample(tmp_path / "shop")
    extra = make_repo(tmp_path / "docs-site")
    before = len(p.list_nodes())
    out = projects.add_folder(p, extra, scan=False)
    assert not out["scanned"] and len(p.list_nodes()) == before and marker_in(extra).is_file()
    p.close()


def test_a_folder_of_another_project_is_refused(home, tmp_path):
    a = build_sample(tmp_path / "shop")
    b = build_sample(tmp_path / "other", name="other")
    with pytest.raises(UserError):
        projects.add_folder(a, b.folder)
    a.close()
    b.close()


def test_forgetting_a_project_removes_the_markers_of_its_extra_folders(home, tmp_path):
    p = build_sample(tmp_path / "shop")
    extra = make_repo(tmp_path / "admin-panel")
    projects.add_folder(p, extra, scan=False)
    p.forget(Registry.open(home))
    assert not marker_in(extra).exists()


def test_the_bridge_adds_a_folder_and_lists_folders(home, tmp_path, monkeypatch):
    api = AppApi()
    p = build_sample(tmp_path / "shop")
    pid = p.id
    p.close()
    extra = make_repo(tmp_path / "admin-panel")
    out = api.add_folder(pid, str(extra))
    assert out["ok"] and out["scanned"]
    folders = api.project_folders(pid)["folders"]
    assert len(folders) == 2 and all(f["exists"] and f["linked"] for f in folders)
    assert api.add_folder(pid, str(tmp_path / "nope"))["ok"] is False
    monkeypatch.chdir(extra)
    assert cli.main(["status"]) == 0  # an editor opened in the extra folder finds the same project
