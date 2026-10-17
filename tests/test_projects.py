"""The create / link logic shared by `brain init` and the desktop app."""
import shutil

import pytest

from brain import projects
from brain.errors import UserError
from brain.marker import find_marker, marker_in
from brain.project import Project
from brain.registry import Registry


def test_inspect_writes_nothing_and_suggests_a_name(home, work):
    check = projects.inspect(work)
    assert check.name == work.name and check.same_marker is None and check.candidates == [] and not check.ignored
    assert list(work.iterdir()) == [] and not home.exists()  # looking is not tracking (R1)


def test_create_makes_an_onboarding_project_with_a_marker(home, work):
    p = projects.create(work, "alpha")
    assert p.state == "onboarding" and p.mode == "confirm" and find_marker(work) is not None
    reg = Registry.open(home)
    assert reg.get("alpha")["id"] == p.id
    reg.close()
    p.close()


def test_a_taken_name_is_refused(home, work, tmp_path):
    projects.create(work, "alpha").close()
    other = tmp_path / "other"
    other.mkdir()
    with pytest.raises(UserError):
        projects.create(other, "alpha")


def test_a_tracked_folder_is_reported_as_already_tracked(home, work):
    projects.create(work, "alpha").close()
    with pytest.raises(UserError, match="already tracked"):
        projects.inspect(work)


def test_a_copied_folder_reports_the_project_it_was_copied_from(home, work, tmp_path):
    projects.create(work, "alpha").close()
    dup = tmp_path / "copy"
    shutil.copytree(work, dup)
    check = projects.inspect(dup)
    assert check.same_marker["name"] == "alpha" and check.candidates == []


def test_a_lost_marker_is_a_question_not_an_attach(home, work):
    projects.create(work, "alpha").close()
    marker_in(work).unlink()
    check = projects.inspect(work)
    assert [c["name"] for c in check.candidates] == ["alpha"] and check.same_marker is None
    assert find_marker(work) is None  # nothing was attached


def test_a_marker_for_an_unknown_project_is_refused(home, work, tmp_path):
    projects.create(work, "alpha").close()
    shutil.rmtree(home)  # the store is gone, the marker is not
    with pytest.raises(UserError, match="unknown project"):
        projects.inspect(work)


def test_link_adds_this_folder_to_the_existing_project(home, work, tmp_path):
    p = projects.create(work, "alpha")
    dup = tmp_path / "copy"
    shutil.copytree(work, dup)
    check = projects.inspect(dup)
    projects.link(dup, check.same_marker)
    assert Project.open_from_cwd(dup).id == p.id
    reg = Registry.open(home)
    assert len(reg.get("alpha")["paths"]) == 2
    reg.close()
    p.close()


def test_creating_in_a_folder_marked_never_track_removes_the_mark(home, work):
    (work / ".brain").mkdir()
    (work / ".brain" / "ignore").write_text("", encoding="utf-8")
    assert projects.inspect(work).ignored
    projects.create(work, "alpha").close()
    assert not (work / ".brain" / "ignore").exists()
