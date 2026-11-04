"""The desktop app's bridge. Every call must do exactly what the matching CLI command does, and never raise into JS."""
import json
import shutil
import sys
from pathlib import Path

import pytest

from brain import cli, review, tools
from brain.marker import find_marker
from brain.project import Project
from brain_app.api import AppApi

from repos import make_repo
from sample_project import build as build_sample

ANSWERS = {"goal": "Sell tailored suits online", "next": "Add rate limiting", "offlimits": ["Never edit billing without review"]}


@pytest.fixture
def api(home):
    return AppApi()


def shape(project: Project):
    return sorted((n.type, n.title, n.status) for n in project.list_nodes())


# ---- reading is free ---------------------------------------------------------------------------------------------------------
def test_listing_projects_creates_nothing(home, api):
    out = api.list_projects()
    assert out == {"ok": True, "projects": []} and not home.exists()


def test_inspecting_a_folder_is_read_only(home, api, work):
    out = api.inspect_folder(str(work))
    assert out["ok"] and out["name"] == work.name and out["needs_choice"] is False
    assert list(work.iterdir()) == [] and not home.exists()


# ---- the Add-project wizard equals `brain init` ----------------------------------------------------------------------------
def test_the_wizard_gives_the_same_result_as_the_cli(home, api, tmp_path, monkeypatch):
    via_app, via_cli = make_repo(tmp_path / "app"), make_repo(tmp_path / "cli")

    created = api.create_project(str(via_app), "tailor-app")
    assert created["ok"] and created["project"]["state"] == "onboarding" and created["items"] > 5
    pid = created["project"]["id"]
    asked = api.interview_questions(pid)
    assert asked["ok"] and {"goal", "next", "offlimits"} <= {q["id"] for q in asked["questions"]}
    assert api.interview_answer(pid, ANSWERS)["ok"]
    items = api.review_items(pid)["items"]
    assert items and all(api.review_decide(pid, i["id"], "approve")["ok"] for i in items)
    done = api.commit(pid)
    assert done["ok"] and done["committed"] == len(items) and done["project"]["state"] == "active"

    monkeypatch.chdir(via_cli)
    assert cli.main(["init", "--yes", "--name", "tailor-cli"]) == 0
    answers = tmp_path / "answers.json"
    answers.write_text(json.dumps(ANSWERS), encoding="utf-8")
    assert cli.main(["interview", "--answers", str(answers)]) == 0
    assert cli.main(["review", "--approve-all", "--commit", "--yes"]) == 0

    a, b = Project.open_from_cwd(via_app), Project.open_from_cwd(via_cli)
    assert shape(a) == shape(b)
    assert (a.dir / "BRIEF.md").read_text(encoding="utf-8").splitlines()[0] == (b.dir / "BRIEF.md").read_text(encoding="utf-8").splitlines()[0]
    a.close(), b.close()


def test_a_folder_that_matches_an_existing_project_needs_a_clear_choice(home, api, tmp_path):
    first = api.create_project(str(make_repo(tmp_path / "orig")), "orig")["project"]
    copy = tmp_path / "copy"
    shutil.copytree(tmp_path / "orig", copy)
    check = api.inspect_folder(str(copy))
    assert check["needs_choice"] and [r["id"] for r in check["rows"]] == [first["id"]]
    refused = api.create_project(str(copy), "copy")  # Brain never guesses (R6)
    assert not refused["ok"] and "link" in refused["error"].lower()
    assert api.create_project(str(copy), "copy", link_id="not-a-project")["ok"] is False
    linked = api.create_project(str(copy), "copy", link_id=first["id"])
    assert linked["ok"] and linked["project"]["id"] == first["id"] and linked.get("linked") is True
    other = tmp_path / "copy2"
    shutil.copytree(tmp_path / "orig", other)
    fresh = api.create_project(str(other), "copy2", new=True)
    assert fresh["ok"] and fresh["project"]["id"] != first["id"]


# ---- review, integrate, state: same functions as the CLI --------------------------------------------------------------------------
def test_review_decisions_have_the_same_effect_as_the_library(home, api, tmp_path):
    p = build_sample(tmp_path / "shop")
    p.set_mode("confirm")
    ids = [json.loads(tools.record_decision(p, t, "c", "r"))["id"] for t in ("Use Redis", "Use Kafka", "Use Nats")]
    assert [i["id"] for i in api.review_items(p.id)["items"]] == sorted(ids) or len(api.review_items(p.id)["items"]) == 3
    assert api.review_decide(p.id, ids[0], "edit", title="Use Redis cache")["ok"]
    assert api.review_decide(p.id, ids[0], "approve")["ok"]
    assert api.review_decide(p.id, ids[1], "reject")["ok"]
    assert p.get_node(ids[0]).title == "Use Redis cache" and p.get_node(ids[1]) is None and p.pending_count() == 1
    assert not api.review_decide(p.id, ids[2], "explode")["ok"]
    p.close()


def test_connecting_an_editor_shows_a_diff_and_matches_the_cli(home, api, tmp_path, monkeypatch):
    p = build_sample(tmp_path / "shop")
    plan = api.plan_integration(p.id, "claude-code")
    assert plan["ok"] and "+++" in plan["diff"] and {Path(c["path"]).name for c in plan["changes"]} >= {".mcp.json", "AGENTS.md"}
    assert not (tmp_path / "shop" / ".mcp.json").exists()  # planning writes nothing
    applied = api.apply_integration(p.id, "claude-code")
    assert applied["ok"] and applied["written"]
    expected = (tmp_path / "shop" / ".mcp.json").read_text(encoding="utf-8")
    again = api.apply_integration(p.id, "claude-code")
    assert again["ok"] and again["written"] == [] and again["message"].startswith("already up to date")
    shutil.copy(tmp_path / "shop" / ".mcp.json", tmp_path / "from_app.json")
    (tmp_path / "shop" / ".mcp.json").unlink()
    monkeypatch.chdir(tmp_path / "shop")
    assert cli.main(["integrate", "claude-code", "--yes"]) == 0
    assert (tmp_path / "shop" / ".mcp.json").read_text(encoding="utf-8") == expected
    p.close()


def test_the_claude_app_is_only_written_with_an_explicit_global_choice(home, api, tmp_path):
    p = build_sample(tmp_path / "shop")
    plan = api.plan_integration(p.id, "claude-app")
    assert plan["ok"] and plan["snippet"] and plan["changes"] == []
    target = tmp_path / "claude_desktop_config.json"
    target.write_text(json.dumps({"mcpServers": {"fs": {"command": "npx"}}}), encoding="utf-8")
    assert api.apply_integration(p.id, "claude-app", global_=True, config_path=str(target))["ok"]
    assert set(json.loads(target.read_text(encoding="utf-8"))["mcpServers"]) == {"fs", "brain"}
    p.close()


def test_pause_resume_and_mode(home, api, tmp_path):
    p = build_sample(tmp_path / "shop")
    assert api.set_state(p.id, "paused")["project"]["state"] == "paused"
    assert api.set_state(p.id, "active")["project"]["state"] == "active"
    assert not api.set_state(p.id, "onboarding")["ok"]  # a project never goes back to onboarding
    assert api.set_mode(p.id, "confirm")["project"]["mode"] == "confirm"
    assert not api.set_mode(p.id, "yolo")["ok"]
    p.close()


def test_forgetting_needs_the_exact_name_typed(home, api, tmp_path):
    p = build_sample(tmp_path / "shop")
    pid, folder, store = p.id, tmp_path / "shop", p.dir
    p.close()
    assert not api.forget(pid, "sample")["ok"] and store.exists()
    assert not api.forget(pid, "")["ok"] and store.exists()
    assert api.forget(pid, "sample-shop")["ok"] and not store.exists() and find_marker(folder) is None
    assert api.list_projects()["projects"] == []


def test_export_writes_the_file_and_will_not_overwrite(home, api, tmp_path):
    p = build_sample(tmp_path / "shop")
    out = tmp_path / "out.json"
    assert api.export(p.id, "json", str(out))["ok"] and json.loads(out.read_text(encoding="utf-8"))["format"] == "brain-export"
    assert not api.export(p.id, "json", str(out))["ok"]
    assert api.export(p.id, "json", str(out), force=True)["ok"]
    p.close()


# ---- isolation and robustness ---------------------------------------------------------------------------------------------------------
def test_each_call_names_one_project_and_bad_ids_are_refused(home, api, tmp_path):
    a, b = build_sample(tmp_path / "a", name="alpha"), build_sample(tmp_path / "b", name="beta")
    items_a = api.review_items(a.id)["items"]
    assert all(i["id"] not in {n.id for n in b.list_nodes()} for i in items_a)
    for bad in ("", "../beta", "..\\beta", "nope", None):
        assert api.review_items(bad)["ok"] is False
        assert api.doctor(bad)["ok"] is False
    a.close(), b.close()


def test_the_bridge_never_raises_into_javascript(home, api):
    calls = [lambda: api.inspect_folder(None), lambda: api.inspect_folder("Z:/does/not/exist"),
             lambda: api.create_project("Z:/does/not/exist", "x"), lambda: api.interview_answer("nope", "not a dict"),
             lambda: api.plan_integration("nope", "vim"), lambda: api.commit("nope"), lambda: api.export("nope", "pdf", "x")]
    for call in calls:
        result = call()
        assert isinstance(result, dict) and result["ok"] is False and isinstance(result["error"], str)
        json.dumps(result)  # everything returned must survive the trip to JavaScript


# ---- health -------------------------------------------------------------------------------------------------------------------------------
def test_health_finds_editor_configs_that_point_at_a_missing_program(home, api, tmp_path):
    p = build_sample(tmp_path / "shop")
    assert api.apply_integration(p.id, "claude-code")["ok"]
    assert api.health()["problems"] == []
    mcp = tmp_path / "shop" / ".mcp.json"
    data = json.loads(mcp.read_text(encoding="utf-8"))
    data["mcpServers"]["brain"]["command"] = str(tmp_path / "Gone" / "brain.exe")
    mcp.write_text(json.dumps(data), encoding="utf-8")
    problems = api.health()["problems"]
    assert len(problems) == 1 and problems[0]["project_id"] == p.id and problems[0]["fix"] == "reconnect"
    assert api.apply_integration(p.id, "claude-code")["ok"]  # Reconnect = re-run integrate
    assert api.health()["problems"] == []
    p.close()


def test_settings_report_version_and_data_folder(home, api):
    s = api.get_settings()
    assert s["ok"] and s["data_dir"] == str(home) and s["version"] and isinstance(s["autostart"], bool)


# ---- chat windows without tools ----------------------------------------------------------------------------------------------------
CHAT_REPLY = """Sure, here is the summary.

BRAIN NOTES
DECISION: Use Postgres | We chose Postgres | The team already runs it
FAILURE: Cache stampede | Cached every key for 1s | Load spiked every second
TASK: Add rate limiting | doing | Wire the limiter into checkout
HANDOFF: schema drafted | rate limiter | finish the limiter | do not log card numbers
DECISION: only two parts | missing
"""


def test_chat_prompt_carries_the_briefing_and_the_format(home, api, tmp_path):
    p = build_sample(tmp_path / "shop")
    text = api.chat_prompt(p.id)["text"]
    assert "BRAIN NOTES" in text and "DECISION:" in text and "idempotency" in text.lower()


def test_chat_notes_become_typed_notes_and_bad_lines_are_reported(home, api, tmp_path):
    p = build_sample(tmp_path / "shop")  # auto mode: notes are written straight away
    before = len(p.list_nodes())
    out = api.chat_capture(p.id, CHAT_REPLY)
    assert out["ok"] and [r["kind"] for r in out["recorded"]] == ["DECISION", "FAILURE", "TASK", "HANDOFF"]
    assert len(out["problems"]) == 1 and "only two parts" in out["problems"][0]
    p2 = Project(p.home, p.id, p.folder)
    assert len(p2.list_nodes()) == before + 4
    assert {n.source_tool for n in p2.list_nodes() if n.title in ("Use Postgres", "Cache stampede")} == {"chat"}
    p2.close()


def test_chat_notes_wait_for_review_in_confirm_mode_and_a_paused_project_refuses(home, api, tmp_path):
    p = build_sample(tmp_path / "shop")
    p.set_mode("confirm")
    out = api.chat_capture(p.id, CHAT_REPLY)
    assert all(r["queued"] for r in out["recorded"])
    assert api.review_items(p.id)["items"]
    p.set_mode("auto"); p.set_state("paused")
    refused = api.chat_capture(p.id, CHAT_REPLY)
    assert refused["ok"] and not refused["recorded"] and len(refused["rejected"]) == 4


def test_chat_capture_rejects_text_without_notes(home, api, tmp_path):
    p = build_sample(tmp_path / "shop")
    assert api.chat_capture(p.id, "thanks, nothing to record")["ok"] is False
    assert api.chat_capture(p.id, "")["ok"] is False


# ---- one-step connect ---------------------------------------------------------------------------------------------------------------
def test_connect_all_previews_then_writes_then_is_idempotent(home, api, tmp_path):
    p = build_sample(tmp_path / "shop")
    mcp, cursor = p.folder / ".mcp.json", p.folder / ".cursor" / "mcp.json"
    for f in (mcp, cursor):
        f.unlink(missing_ok=True)
    preview = api.connect_all(p.id, ["claude-code", "cursor"])
    assert preview["ok"] and not preview["applied"] and not mcp.exists() and not cursor.exists()
    done = api.connect_all(p.id, ["claude-code", "cursor"], True)
    assert done["ok"] and mcp.is_file() and cursor.is_file()
    again = api.connect_all(p.id, ["claude-code", "cursor"], True)
    assert all(e["up_to_date"] for e in again["editors"])


def test_brain_connect_command(home, tmp_path, monkeypatch, capsys):
    p = build_sample(tmp_path / "shop")
    (p.folder / ".cursor" / "mcp.json").unlink(missing_ok=True)
    monkeypatch.chdir(p.folder)
    assert cli.main(["connect", "--editor", "cursor", "--yes"]) == 0
    assert (p.folder / ".cursor" / "mcp.json").is_file() and "Connected cursor" in capsys.readouterr().out
    assert cli.main(["connect", "--editor", "cursor", "--yes"]) == 0


def test_a_running_claude_app_blocks_only_its_own_step(home, api, tmp_path, monkeypatch):
    from brain import integrate

    p = build_sample(tmp_path / "shop")
    cfg = tmp_path / "claude_desktop_config.json"
    monkeypatch.setattr(integrate, "claude_desktop_config_path", lambda: cfg)
    monkeypatch.setattr(integrate, "claude_app_running", lambda: True)
    out = api.connect_all(p.id, ["cursor", "claude-app"], True)
    rows = {e["editor"]: e for e in out["editors"]}
    assert rows["claude-app"]["blocked"] and not cfg.exists() and (p.folder / ".cursor" / "mcp.json").is_file()
    monkeypatch.setattr(integrate, "claude_app_running", lambda: False)
    assert api.connect_all(p.id, ["claude-app"], True)["ok"] and "brain" in json.loads(cfg.read_text(encoding="utf-8"))["mcpServers"]


def test_antigravity_writes_the_global_config_and_keeps_other_servers(home, api, tmp_path, monkeypatch):
    import os

    p = build_sample(tmp_path / "shop")
    cfg = Path(os.environ["BRAIN_ANTIGRAVITY_CONFIG"])
    cfg.write_text(json.dumps({"mcpServers": {"unity-mcp": {"command": "x"}}}), encoding="utf-8")
    assert api.connect_all(p.id, ["antigravity"], True)["ok"]
    servers = json.loads(cfg.read_text(encoding="utf-8"))["mcpServers"]
    assert set(servers) == {"unity-mcp", "brain"} and "--active" in servers["brain"]["args"]
