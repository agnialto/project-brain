"""Tests for hard rules R1-R9 (PRD section 2). Written before the features."""
import re
from pathlib import Path

import pytest

from brain import cli
from brain.errors import StateError, ValidationError
from brain.models import Edge, Node, new_id

from conftest import decision


def snapshot(root: Path):
    return sorted(str(p.relative_to(root)) for p in root.rglob("*")) if root.exists() else []


# R1 - opt-in only ------------------------------------------------------------
def test_r1_untracked_folder_is_invisible(home, work, monkeypatch, capsys):
    monkeypatch.chdir(work)
    before = snapshot(work)
    for argv in (["status"], ["hook", "session-start"], ["hook", "pre-edit", "x.py"]):
        assert cli.main(argv) == 0
    assert cli.main(["pause"]) == 1
    assert cli.main(["rebuild"]) == 1
    for argv in (["search", "anything"], ["export"], ["promote", "dec_2026-01-01_ffff"], ["promote", "--list"]):
        assert cli.main(argv) == 1, argv
    assert cli.main(["list"]) == 0
    assert snapshot(work) == before
    assert not home.exists()
    out = capsys.readouterr().out
    assert "tracked: false" in out


def test_r1_hook_is_silent_when_untracked(home, work, monkeypatch, capsys):
    monkeypatch.chdir(work)
    cli.main(["hook", "session-start"])
    assert capsys.readouterr().out == ""


# R2 - only the human creates projects ----------------------------------------
def test_r2_creation_only_via_cli(home, work, monkeypatch):
    monkeypatch.chdir(work)
    assert cli.main(["init", "--yes", "--name", "alpha"]) == 0
    assert (work / ".brain" / "project.toml").exists()


# R3 - hard isolation -----------------------------------------------------------
def test_r3_projects_never_share_data(make_project, tmp_path):
    a_dir, b_dir = tmp_path / "a", tmp_path / "b"
    a_dir.mkdir(), b_dir.mkdir()
    a = make_project(a_dir, "alpha")
    b = make_project(b_dir, "beta")
    na = decision("Use postgres", "Postgres for the billing ledger.")
    nb = decision("Use postgres", "Postgres for the billing ledger.")
    a.add_node(na)
    b.add_node(nb)
    assert a.dir != b.dir
    assert a.get_node(nb.id) is None and b.get_node(na.id) is None
    for q in ("postgres", "billing ledger", "' OR 1=1 --", "beta", "../beta"):
        assert {n.id for n, _ in a.search_vectors(q, 10)} <= {na.id}
        assert {n.id for n, _ in b.search_vectors(q, 10)} <= {nb.id}


# R5 - local only -----------------------------------------------------------------
def test_r5_no_network_imports_in_source():
    src = Path(__file__).parent.parent / "src" / "brain"
    banned = re.compile(r"^\s*(import|from)\s+(socket|http|urllib|requests|httpx|aiohttp|ftplib|smtplib)\b", re.M)
    # ollama.py may call a local Ollama and viewer.py may listen on 127.0.0.1; both are loopback-only (see test_worker
    # and test_viewer). Nothing else touches the network.
    offenders = [str(p) for p in src.rglob("*.py")
                 if p.name not in ("ollama.py", "viewer.py") and banned.search(p.read_text(encoding="utf-8"))]
    assert offenders == []


# R6 - never guess -----------------------------------------------------------------
def test_r6_status_must_be_known(make_project, work):
    p = make_project(work)
    n = decision()
    n.status = "probably"
    with pytest.raises(ValidationError):
        p.add_node(n)


# R7 - typed notes only -------------------------------------------------------------
def test_r7_only_typed_structured_records(make_project, work):
    p = make_project(work)
    bad_type = decision()
    bad_type.type = "ChatTranscript"
    with pytest.raises(ValidationError):
        p.add_node(bad_type)
    with pytest.raises(ValidationError):
        p.add_node(decision(transcript="user: hi\nassistant: hello"))
    long_title = decision(title="one two three four five six seven eight nine ten eleven twelve thirteen")
    with pytest.raises(ValidationError):
        p.add_node(long_title)
    with pytest.raises(ValidationError):
        p.add_node(decision(summary="x" * 301))
    ref = decision()
    ref.source_refs = [{"path": "a.py", "content": "def secret(): ..."}]
    with pytest.raises(ValidationError):
        p.add_node(ref)


# R8 - markdown is the source of truth ------------------------------------------------
def test_r8_rebuild_restores_counts_and_search(make_project, work):
    p = make_project(work)
    n1 = decision("Use SQLite", "SQLite stores the registry.")
    n2 = decision("Use LanceDB", "LanceDB stores vectors per project.")
    p.add_node(n1)
    p.add_node(n2, edges=[Edge(n2.id, n1.id, "RELATES_TO")])
    before_counts = p.counts()
    before_search = [(n.id, round(s, 6)) for n, s in p.search_vectors("vectors lancedb", 5)]
    assert (p.dir / "notes" / "decision" / f"{n1.id}.md").exists()
    result = p.rebuild()
    assert result["errors"] == []
    assert p.counts() == before_counts
    assert [(n.id, round(s, 6)) for n, s in p.search_vectors("vectors lancedb", 5)] == before_search


def test_r8_rebuild_after_deleting_graph_and_vectors(make_project, work):
    p = make_project(work)
    n = decision()
    p.add_node(n)
    counts = p.counts()
    p.close()
    (p.dir / "graph.sqlite").unlink()
    import shutil
    for artifact in (p.dir / "vectors", p.dir / "vectors.sqlite"):  # whichever backend this project uses
        shutil.rmtree(artifact) if artifact.is_dir() else artifact.unlink(missing_ok=True)
    p.rebuild()
    assert p.counts() == counts
    assert p.get_node(n.id).title == n.title


# R9 - onboarding gate ------------------------------------------------------------------
def test_r9_writes_rejected_until_active(make_project, work):
    p = make_project(work, activate=False)
    assert p.state == "onboarding"
    with pytest.raises(StateError):
        p.add_node(decision())
    p.set_state("active")
    p.add_node(decision())
    p.set_state("paused")
    with pytest.raises(StateError):
        p.add_node(decision())
    assert p.counts()["nodes"] == 1  # reads still work while paused


def test_r9_cli_init_starts_in_onboarding(home, work, monkeypatch):
    monkeypatch.chdir(work)
    cli.main(["init", "--yes", "--name", "alpha"])
    from brain.project import Project

    p = Project.open_from_cwd(work)
    assert p.state == "onboarding"
    p.close()
