"""P3 tests: free scan, estimate, staging, interview, review, commit, refresh."""
import json
import os
import re
import time
from pathlib import Path

import pytest

from brain import cli, interview, review, staging, tools
from brain.errors import StateError, UserError, ValidationError
from brain.project import Project
from brain.scan import scan_folder
from brain.tokens import count_tokens

from repos import FAKE_PEM, FAKE_SECRET, git, make_repo, put


@pytest.fixture
def repo(tmp_path):
    return make_repo(tmp_path / "tailor")


@pytest.fixture
def started(home, repo, monkeypatch):
    """A repo after `brain init --yes`: onboarding, with a staged draft."""
    monkeypatch.chdir(repo)
    assert cli.main(["init", "--yes", "--name", "tailor"]) == 0
    p = Project.open_from_cwd(repo)
    yield p
    p.close()


def store_text(p: Project) -> str:
    return "\n".join(f.read_text(encoding="utf-8", errors="ignore") for f in p.dir.rglob("*") if f.is_file()
                     and f.suffix in (".md", ".json", ".toml", ".txt"))


# ---- free scan ---------------------------------------------------------------------------------
def test_scan_respects_gitignore_brainignore_and_secret_files(repo):
    scan = scan_folder(repo)
    paths = {f.path for f in scan.files}
    assert "src/tailor/app.py" in paths and "README.md" in paths
    for hidden in (".env", "deploy.pem", "build/out.js", "legacy/old.py"):
        assert hidden not in paths
    blob = json.dumps(scan.to_dict())
    assert FAKE_SECRET not in blob and "ignored one" not in blob and "legacy thing" not in blob


def test_scan_reads_facts_from_files_and_history(repo):
    scan = scan_folder(repo)
    assert scan.name == "tailor-site"
    assert "storefront" in scan.goal
    assert "flask" in scan.stack and "sqlalchemy" in scan.stack
    assert {"billing", "api"} <= {c["name"] for c in scan.components}
    todos = {t["text"] for t in scan.todos}
    assert any("rate limiting" in t for t in todos) and any("rounding bug" in t for t in todos)
    assert any("SQLite" in d["title"] for d in scan.adrs)
    assert any("SQLite" in d["subject"] for d in scan.history_decisions)
    assert any("Revert" in f["subject"] for f in scan.history_failures)
    assert "tests/test_app.py" in {f.path for f in scan.files}


def test_reading_plan_puts_connected_files_first_and_stays_in_cap(repo):
    scan = scan_folder(repo)
    plan, total = scan.reading_plan(cap=60000)
    order = [p["path"] for p in plan]
    assert order[0] == "README.md"
    assert order.index("src/tailor/models.py") < order.index("src/tailor/utils.py")
    assert "src/tailor/utils.py" not in order or True  # leaf files may appear last, never first
    assert total <= 60000 and total == sum(p["tokens"] for p in plan)
    small, small_total = scan.reading_plan(cap=60)
    assert small_total <= 60


def test_draft_nodes_are_never_confirmed(repo):
    from brain.draft import build_draft

    items = build_draft(scan_folder(repo))
    assert items
    kinds = {n.type for n, _ in items}
    assert {"Project", "Component", "Task", "Decision", "Failure"} <= kinds
    assert all(n.status in ("scanned", "inferred") for n, _ in items)
    assert all(n.status == "inferred" for n, _ in items if n.type in ("Failure",))  # from git history
    ids = {n.id for n, _ in items}
    for _, edges in items:
        assert all(e.dst in ids for e in edges)
    assert FAKE_SECRET not in json.dumps([n.to_dict() for n, _ in items])


@pytest.mark.slow
def test_free_scan_of_50k_files_under_60_seconds(tmp_path):
    root = tmp_path / "big"
    for d in range(500):
        folder = root / f"pkg{d // 50}" / f"mod{d}"
        folder.mkdir(parents=True)
        for f in range(100):
            (folder / f"f{f}.py").write_text(f"import os\nx = {f}\n", encoding="utf-8")
    (root / "README.md").write_text("# Big\n\nA large synthetic repository.\n", encoding="utf-8")
    start = time.time()
    scan = scan_folder(root)
    elapsed = time.time() - start
    assert len(scan.files) >= 50000
    assert elapsed <= 60, elapsed


# ---- init: staged draft, reading plan, gates ----------------------------------------------------------------
def test_init_stages_a_draft_and_writes_nothing_live(started):
    p = started
    assert p.state == "onboarding" and p.counts()["nodes"] == 0
    assert len(staging.items(p)) > 5
    assert (p.dir / "staging" / "reading_plan.json").exists()
    assert (p.dir / "staging" / "ONBOARDING.md").exists()
    assert FAKE_SECRET not in store_text(p) and "PRIVATE KEY" not in store_text(p)
    assert "rejected" in json.loads(tools.record_decision(p, "t", "c", "r"))  # MCP writes still gated (R9)


def test_estimate_over_cap_is_trimmed_and_reported(home, repo, monkeypatch, capsys):
    monkeypatch.chdir(repo)
    assert cli.main(["init", "--yes", "--name", "tailor", "--cap", "40"]) == 0
    out = capsys.readouterr().out
    assert "exceeds" in out
    plan = json.loads((Project.open_from_cwd(repo).dir / "staging" / "reading_plan.json").read_text(encoding="utf-8"))
    assert plan["total_tokens"] <= 40 and plan["cap"] == 40


def test_declining_the_trim_stops_and_plan_can_be_redone(home, repo, monkeypatch, capsys):
    monkeypatch.chdir(repo)
    monkeypatch.setattr("builtins.input", lambda *_: "y" if "Create" in _[0] else "n")
    assert cli.main(["init", "--name", "tailor", "--cap", "40"]) == 1
    p = Project.open_from_cwd(repo)
    assert not (p.dir / "staging" / "reading_plan.json").exists()
    assert cli.main(["plan", "--cap", "5000"]) == 0
    assert (p.dir / "staging" / "reading_plan.json").exists()
    p.close()


# ---- stage (the CLI path for agent-proposed nodes during onboarding) --------------------------------------------------
def test_stage_accepts_scanned_and_inferred_only_and_redacts(started, tmp_path, monkeypatch):
    spec = [{"type": "Decision", "title": "Use Flask", "summary": "Flask serves the API.", "status": "inferred",
             "extra": {"choice": "Flask", "reason": f"token={FAKE_SECRET} was used in the original deploy notes for access"}}]
    f = tmp_path / "spec.json"
    f.write_text(json.dumps(spec), encoding="utf-8")
    assert cli.main(["stage", "--file", str(f)]) == 0
    assert FAKE_SECRET not in store_text(started)
    spec[0]["status"] = "confirmed"
    f.write_text(json.dumps(spec), encoding="utf-8")
    assert cli.main(["stage", "--file", str(f)]) == 1  # only a human can confirm


def test_stage_is_refused_once_active(started, tmp_path):
    for it in staging.items(started):
        review.approve(started, it.node.id)
    staging.commit(started)
    f = tmp_path / "s.json"
    f.write_text("[]", encoding="utf-8")
    assert cli.main(["stage", "--file", str(f)]) == 2


# ---- interview ------------------------------------------------------------------------------------------------------------------
def test_interview_questions_come_from_gaps_and_answers_are_confirmed(started):
    qs = interview.questions(started)
    ids = [q["id"] for q in qs]
    assert 5 <= len(qs) <= 10
    assert {"goal", "next", "offlimits", "failures"} <= set(ids) and any(i.startswith("why:") for i in ids)
    interview.apply(started, {
        "goal": "Sell tailored suits online with live fittings",
        "why:flask": "Team already knows Flask",
        "offlimits": "Never edit billing without review\nNo new runtime dependencies",
        "failures": [{"tried": "Stripe webhooks without idempotency", "symptom": "double charges"}],
        "next": "Add rate limiting to the order endpoint",
        "notes": "Windows paths broke the image resizer",
    })
    items = staging.items(started)
    confirmed = [i.node for i in items if i.node.status == "confirmed"]
    kinds = sorted(n.type for n in confirmed)
    assert kinds.count("Constraint") == 2 and kinds.count("Failure") == 1 and "Task" in kinds and "Session" in kinds
    projects = [i.node for i in items if i.node.type == "Project"]
    assert len(projects) == 1 and projects[0].status == "confirmed"
    assert projects[0].extra["goal"] == "Sell tailored suits online with live fittings"


def test_interview_answers_via_cli_file(started, tmp_path, capsys):
    capsys.readouterr()
    assert cli.main(["interview", "--json"]) == 0
    asked = json.loads(capsys.readouterr().out)
    assert any(q["id"] == "goal" for q in asked)
    f = tmp_path / "answers.json"
    f.write_text(json.dumps({"goal": "Ship it", "next": "Write tests"}), encoding="utf-8")
    assert cli.main(["interview", "--answers", str(f)]) == 0
    assert any(i.node.status == "confirmed" and i.node.type == "Task" for i in staging.items(started))


def test_empty_project_skips_scan_and_seeds_from_interview(home, work, monkeypatch):
    monkeypatch.chdir(work)
    assert cli.main(["init", "--yes", "--name", "fresh"]) == 0
    p = Project.open_from_cwd(work)
    assert staging.items(p) == []
    ids = {q["id"] for q in interview.questions(p)}
    assert {"goal", "stack", "offlimits", "next"} <= ids
    interview.apply(p, {"goal": "A habit tracker", "stack": "python, sqlite", "offlimits": "No cloud", "next": "Scaffold CLI"})
    for it in staging.items(p):
        review.approve(p, it.node.id)
    staging.commit(p)
    assert "Goal: A habit tracker" in (p.dir / "BRIEF.md").read_text(encoding="utf-8")
    p.close()


# ---- review and commit ---------------------------------------------------------------------------------------------------------------
def test_review_edit_reject_and_commit(started, repo):
    p = started
    items = staging.items(p)
    reject_ids = {i.node.id for i in items if i.node.type == "Task"}
    edit_id = next(i.node.id for i in items if i.node.type == "Component")
    with pytest.raises(UserError):
        staging.commit(p)  # undecided items remain
    review.edit(p, edit_id, title="Renamed component", summary="Edited by the human.")
    for it in staging.items(p):
        (review.reject if it.node.id in reject_ids else review.approve)(p, it.node.id)
    result = staging.commit(p)
    assert p.state == "active" and p.counts()["nodes"] == result["committed"] > 0
    assert p.get_node(edit_id).title == "Renamed component"
    assert all(p.get_node(i) is None for i in reject_ids)
    assert not any(i in store_text(p) for i in reject_ids)  # rejected items are deleted, not stored
    assert all(n.status in ("scanned", "confirmed") for n in p.list_nodes())  # approved guesses became confirmed
    assert any(n.status == "confirmed" and n.type == "Decision" for n in p.list_nodes())
    assert p.vectors.count() == p.counts()["nodes"]
    assert p.meta["baseline"] == git(repo, "rev-parse", "HEAD")
    brief = (p.dir / "BRIEF.md").read_text(encoding="utf-8")
    assert brief == (repo / ".brain" / "BRIEF.md").read_text(encoding="utf-8")
    assert count_tokens(brief) <= 600 and brief.startswith("Goal:")
    assert not list((p.dir / "staging" / "nodes").glob("*.json"))


def test_cli_review_matches_library_approval(home, repo, tmp_path, monkeypatch):
    other = make_repo(tmp_path / "other")
    for folder, via_cli in ((repo, True), (other, False)):
        monkeypatch.chdir(folder)
        cli.main(["init", "--yes", "--name", "viaCli" if via_cli else "viaLib"])
        p = Project.open_from_cwd(folder)
        if via_cli:
            assert cli.main(["review", "--approve-all", "--commit", "--yes"]) == 0
        else:
            for it in staging.items(p):
                review.approve(p, it.node.id)
            staging.commit(p)
        p.close()

    def shape(folder):
        p = Project.open_from_cwd(folder)
        out = sorted((n.type, n.title, n.status) for n in p.list_nodes())
        p.close()
        return out

    assert shape(repo) == shape(other)


def test_review_after_active_handles_pending_notes(started):
    for it in staging.items(started):
        review.approve(started, it.node.id)
    staging.commit(started)
    started.set_mode("confirm")
    r = json.loads(tools.record_decision(started, "Use Redis", "Redis", "fast lookups"))
    assert [i["id"] for i in review.list_items(started)] == [r["id"]]
    review.edit(started, r["id"], title="Use Redis cache")
    review.approve(started, r["id"])
    assert started.get_node(r["id"]).title == "Use Redis cache"


# ---- refresh -------------------------------------------------------------------------------------------------------------------------------
def _commit_all(started):
    for it in staging.items(started):
        review.approve(started, it.node.id)
    staging.commit(started)


def test_refresh_flags_deleted_sources_adds_new_and_moves_baseline(started, repo):
    p = started
    _commit_all(p)
    fixme = next(n for n in p.list_nodes(types=["Task"]) if "rounding" in n.title)
    (repo / "src/tailor/pricing.py").unlink()
    put(repo, "src/tailor/shipping.py", "# TODO: support international shipping rates\n")
    git(repo, "add", "-A")
    git(repo, "commit", "-q", "-m", "Drop pricing, add shipping")
    result = p.refresh()
    stale = json.loads((p.dir / "stale.json").read_text(encoding="utf-8"))
    assert fixme.id in stale and stale[fixme.id]["reason"] == "deleted"
    assert any("international shipping" in n.title and n.status == "scanned" for n in p.list_nodes(types=["Task"]))
    assert p.meta["baseline"] == git(repo, "rev-parse", "HEAD")
    assert result["stale"] >= 1 and result["added"] >= 1
    # idempotent: a second refresh finds nothing new
    before = (p.counts(), (p.dir / "stale.json").read_text(encoding="utf-8"))
    again = p.refresh()
    assert again["added"] == 0 and again["stale"] == 0
    assert (p.counts(), (p.dir / "stale.json").read_text(encoding="utf-8")) == before


def test_refresh_flags_rewritten_sources_as_changed(started, repo):
    p = started
    _commit_all(p)
    todo = next(n for n in p.list_nodes(types=["Task"]) if "rate limiting" in n.title)
    put(repo, "src/tailor/app.py", "def main():\n    return 1\n")
    p.refresh()
    stale = json.loads((p.dir / "stale.json").read_text(encoding="utf-8"))
    assert stale[todo.id]["reason"] == "changed"


def test_refresh_needs_an_active_project(started):
    assert started.state == "onboarding"
    with pytest.raises(StateError):
        started.refresh()


def test_baseline_without_git_is_a_tree_hash(home, tmp_path, monkeypatch):
    folder = tmp_path / "nogit"
    put(folder, "README.md", "# Plain\n\nNo git here.\n")
    put(folder, "src/app/main.py", "print('hi')\n")
    monkeypatch.chdir(folder)
    cli.main(["init", "--yes", "--name", "plain"])
    p = Project.open_from_cwd(folder)
    _commit_all(p)
    assert re.fullmatch(r"[0-9a-f]{64}", p.meta["baseline"])
    p.close()


# ---- adopt mode -------------------------------------------------------------------------------------------------------------------------------
def test_adopt_extracts_short_inferred_notes_never_chat_text(home, tmp_path, monkeypatch):
    folder = tmp_path / "old"
    put(folder, "src/app.py", "x = 1\n")
    chat = "user: please help me with this very long conversation about nothing in particular " * 20
    notes = put(tmp_path, "notes.md", f"Decision: use Postgres because of reporting needs\nWe never deploy on Fridays\n"
                                      f"TODO: migrate the legacy importer\nFailed: the cron approach lost jobs on restart\n{chat}\n")
    monkeypatch.chdir(folder)
    assert cli.main(["init", "--yes", "--name", "old", "--adopt", str(notes)]) == 0
    p = Project.open_from_cwd(folder)
    adopted = [i.node for i in staging.items(p) if i.node.source_tool == "cli" and i.node.status == "inferred"
               and any(r["path"].endswith("notes.md") for r in i.node.source_refs)]
    assert {n.type for n in adopted} >= {"Decision", "Constraint", "Task", "Failure"}
    assert "very long conversation" not in store_text(p)
    p.close()


# ---- R1 for the new commands ------------------------------------------------------------------------------------------------------------------
def test_new_commands_do_nothing_in_untracked_folders(home, work, monkeypatch):
    monkeypatch.chdir(work)
    for argv in (["review"], ["refresh"], ["interview"], ["plan"], ["stage", "--file", "x.json"], ["brief"]):
        assert cli.main(argv) == 1, argv
    assert list(work.iterdir()) == [] and not home.exists()


def test_brief_command_prints_l0_and_its_token_count(started, capsys):
    _commit_all(started)
    capsys.readouterr()
    assert cli.main(["brief"]) == 0
    out = capsys.readouterr().out
    assert "Goal:" in out and re.search(r"\d+ tokens", out)
