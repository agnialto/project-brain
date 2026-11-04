"""P4 tests: `brain integrate` for four editors and the `brain hook` entry points."""
import json
import os
import subprocess
import sys
import time
from pathlib import Path

import pytest

from brain import cli, hooks, tools
from brain.project import Project
from brain.tokens import count_tokens
from sample_project import build as build_sample

START = "<!-- brain:start -->"
END = "<!-- brain:end -->"


@pytest.fixture
def sample(home, tmp_path, monkeypatch):
    folder = tmp_path / "shop"
    project = build_sample(folder)
    monkeypatch.chdir(folder)
    yield project, folder
    project.close()


def jread(path) -> dict:
    return json.loads(Path(path).read_text(encoding="utf-8"))


def tree(folder: Path) -> dict:
    return {str(p.relative_to(folder)): p.read_bytes() for p in folder.rglob("*")
            if p.is_file() and ".git" not in p.parts}


# ---- Claude Code ---------------------------------------------------------------------------------------------
def test_claude_code_files(sample):
    p, folder = sample
    assert cli.main(["integrate", "claude-code", "--yes"]) == 0
    entry = jread(folder / ".mcp.json")["mcpServers"]["brain"]
    assert entry["type"] == "stdio" and entry["args"][-3:] == ["mcp", "--source", "claude-code"]
    settings = jread(folder / ".claude" / "settings.local.json")
    assert set(settings["hooks"]) == {"SessionStart", "PreToolUse", "SessionEnd"}
    start = settings["hooks"]["SessionStart"][0]
    assert start["matcher"] == "startup|resume|clear|compact"  # compact re-adds L0: PreCompact cannot inject context
    assert settings["hooks"]["PreToolUse"][0]["matcher"] == "Edit|Write|MultiEdit|NotebookEdit"
    handler = start["hooks"][0]
    assert handler["type"] == "command" and handler["args"][-2:] == ["hook", "session-start"]
    assert settings["enabledMcpjsonServers"] == ["brain"]
    allow = set(settings["permissions"]["allow"])
    assert "mcp__brain__get_briefing" in allow and "mcp__brain__check_before" in allow
    assert not any("record_" in a or "end_session" in a or "update_task" in a for a in allow)  # writes still prompt
    assert (folder / "CLAUDE.md").read_text(encoding="utf-8").count("@AGENTS.md") == 1
    agents = (folder / "AGENTS.md").read_text(encoding="utf-8")
    assert START in agents and END in agents and "get_briefing" in agents and ".brain/BRIEF.md" in agents
    assert ".brain/" in (folder / ".gitignore").read_text(encoding="utf-8")


def test_a_custom_brain_home_travels_into_the_server_config(sample, home):
    p, folder = sample
    for editor, path in (("claude-code", folder / ".mcp.json"), ("cursor", folder / ".cursor/mcp.json"),
                         ("antigravity", Path(os.environ["BRAIN_ANTIGRAVITY_CONFIG"]))):
        assert cli.main(["integrate", editor, "--yes"]) == 0
        assert jread(path)["mcpServers"]["brain"]["env"] == {"BRAIN_HOME": str(home)}  # editors do not pass our shell env


def test_integrate_is_idempotent(sample, capsys):
    p, folder = sample
    cli.main(["integrate", "claude-code", "--yes"])
    before = tree(folder)
    capsys.readouterr()
    assert cli.main(["integrate", "claude-code", "--yes"]) == 0
    assert "already up to date" in capsys.readouterr().out
    assert tree(folder) == before


def test_integrate_preserves_user_config(sample):
    p, folder = sample
    (folder / ".mcp.json").write_text(json.dumps({"mcpServers": {"other": {"command": "x"}}}), encoding="utf-8")
    (folder / ".claude").mkdir()
    (folder / ".claude" / "settings.local.json").write_text(json.dumps({
        "permissions": {"allow": ["Bash(ls)"]},
        "hooks": {"SessionStart": [{"matcher": "startup", "hooks": [{"type": "command", "command": "echo hi"}]}]},
    }), encoding="utf-8")
    (folder / "CLAUDE.md").write_text("# My rules\nBe nice\n", encoding="utf-8")
    (folder / "AGENTS.md").write_text("# Team\n\nHouse style\n", encoding="utf-8")
    assert cli.main(["integrate", "claude-code", "--yes"]) == 0
    assert set(jread(folder / ".mcp.json")["mcpServers"]) == {"other", "brain"}
    settings = jread(folder / ".claude" / "settings.local.json")
    assert "Bash(ls)" in settings["permissions"]["allow"]
    commands = [h.get("command") for g in settings["hooks"]["SessionStart"] for h in g["hooks"]]
    assert "echo hi" in commands and len(commands) == 2
    assert (folder / "CLAUDE.md").read_text(encoding="utf-8").startswith("# My rules\nBe nice")
    assert "@AGENTS.md" in (folder / "CLAUDE.md").read_text(encoding="utf-8")
    agents = (folder / "AGENTS.md").read_text(encoding="utf-8")
    assert agents.startswith("# Team") and "House style" in agents and START in agents


def test_shows_a_diff_and_declining_writes_nothing(sample, monkeypatch, capsys):
    p, folder = sample
    before = tree(folder)
    monkeypatch.setattr("builtins.input", lambda *_: "n")
    assert cli.main(["integrate", "claude-code"]) == 1
    out = capsys.readouterr().out
    assert "+++" in out and ".mcp.json" in out and "AGENTS.md" in out
    assert tree(folder) == before


def test_block_is_replaced_in_place_and_user_text_survives(sample):
    p, folder = sample
    cli.main(["integrate", "cursor", "--yes"])
    agents = folder / "AGENTS.md"
    text = agents.read_text(encoding="utf-8")
    agents.write_text("Intro\n\n" + text.replace("get_briefing", "STALE") + "\nOutro\n", encoding="utf-8")
    cli.main(["integrate", "cursor", "--yes"])
    fixed = agents.read_text(encoding="utf-8")
    assert fixed.count(START) == 1 and "STALE" not in fixed and fixed.startswith("Intro") and "Outro" in fixed


def test_untracked_folder_is_refused_and_untouched(home, work, monkeypatch):
    monkeypatch.chdir(work)
    for editor in ("claude-code", "cursor", "antigravity", "claude-app"):
        assert cli.main(["integrate", editor, "--yes"]) == 1
    assert list(work.iterdir()) == [] and not home.exists()


# ---- Cursor, Antigravity, Claude app --------------------------------------------------------------------------------
def test_cursor_files(sample):
    p, folder = sample
    assert cli.main(["integrate", "cursor", "--yes"]) == 0
    entry = jread(folder / ".cursor" / "mcp.json")["mcpServers"]["brain"]
    assert entry["args"][-3:] == ["mcp", "--source", "cursor"]
    rule = (folder / ".cursor" / "rules" / "brain.mdc").read_text(encoding="utf-8")
    assert rule.startswith("---\n") and "alwaysApply: true" in rule and "get_briefing" in rule
    assert START in (folder / "AGENTS.md").read_text(encoding="utf-8")
    assert not (folder / ".cursor" / "hooks.json").exists()  # hooks are opt-in


def test_cursor_hooks_are_opt_in(sample):
    p, folder = sample
    assert cli.main(["integrate", "cursor", "--with-hooks", "--yes"]) == 0
    hooks_json = jread(folder / ".cursor" / "hooks.json")
    assert hooks_json["version"] == 1
    cmd = hooks_json["hooks"]["sessionStart"][0]
    assert cmd["type"] == "command" and "session-start" in cmd["command"] and "--format cursor" in cmd["command"]


def test_antigravity_files(sample):
    p, folder = sample
    assert cli.main(["integrate", "antigravity", "--yes"]) == 0
    entry = jread(os.environ["BRAIN_ANTIGRAVITY_CONFIG"])["mcpServers"]["brain"]  # global file: it serves the active project
    assert entry["args"][-4:] == ["mcp", "--active", "--source", "antigravity"]
    assert not (folder / ".agents" / "mcp_config.json").exists()
    # Antigravity loads a root AGENTS.md as always-on, so a second rules file would only repeat the block
    assert START in (folder / "AGENTS.md").read_text(encoding="utf-8")
    assert not (folder / ".agents" / "rules").exists()


def test_claude_app_prints_a_snippet_unless_global(sample, tmp_path, capsys):
    p, folder = sample
    before = tree(folder)
    assert cli.main(["integrate", "claude-app", "--yes"]) == 0
    out = capsys.readouterr().out
    assert '"--active"' in out and f"brain use {p.name}" in out
    assert tree(folder) == before


def test_claude_app_global_merges_into_its_config(sample, tmp_path):
    p, folder = sample
    cfg = tmp_path / "claude_desktop_config.json"
    cfg.write_text(json.dumps({"mcpServers": {"fs": {"command": "npx"}}, "theme": "dark"}), encoding="utf-8")
    assert cli.main(["integrate", "claude-app", "--global", "--config-path", str(cfg), "--yes"]) == 0
    data = jread(cfg)
    assert data["theme"] == "dark" and set(data["mcpServers"]) == {"fs", "brain"}
    assert data["mcpServers"]["brain"]["args"][-4:] == ["mcp", "--active", "--source", "claude-app"]
    assert (Path(os.environ["BRAIN_HOME"]) / "active_project").read_text(encoding="utf-8").strip() == p.id


# ---- hooks ---------------------------------------------------------------------------------------------------------------------
def payload(folder, **kw):
    return {"cwd": str(folder), "session_id": "s1", **kw}


def test_session_start_injects_l0_within_budget(sample):
    p, folder = sample
    out = hooks.run("session-start", payload(folder, source="startup"))
    assert "Goal: Online shop with a reliable checkout" in out and "idempotency key" in out
    assert "double-charged" in out and count_tokens(out) <= 650


def test_session_start_after_compaction_re_adds_l0(sample):
    p, folder = sample
    assert hooks.run("session-start", payload(folder, source="compact")) == hooks.run("session-start", payload(folder, source="startup"))


def test_session_start_cursor_format_is_json(sample):
    p, folder = sample
    data = json.loads(hooks.run("session-start", payload(folder), fmt="cursor"))
    assert "Goal:" in data["additional_context"]


def test_session_start_during_onboarding_only_says_so(home, tmp_path, monkeypatch):
    folder = tmp_path / "fresh"
    folder.mkdir()
    monkeypatch.chdir(folder)
    cli.main(["init", "--yes", "--name", "fresh"])
    out = hooks.run("session-start", payload(folder))
    assert "onboarding" in out and count_tokens(out) < 80


def test_pre_edit_warns_for_a_linked_failure(sample):
    p, folder = sample
    for path in (str(folder / "src" / "shop" / "checkout.py"), "src/shop/checkout.py"):
        out = hooks.run("pre-edit", payload(folder, tool_input={"file_path": path}))
        ctx = json.loads(out)["hookSpecificOutput"]
        assert ctx["hookEventName"] == "PreToolUse" and "double-charged" in ctx["additionalContext"]
        assert "idempotency key" in ctx["additionalContext"]  # the recorded fix travels with the warning
    # a sibling file in the same component is covered through the component link
    sib = hooks.run("pre-edit", payload(folder, tool_input={"file_path": "src/shop/cart.py"}))
    assert "double-charged" in sib


def test_pre_edit_is_silent_for_unrelated_files(sample):
    p, folder = sample
    assert hooks.run("pre-edit", payload(folder, tool_input={"file_path": "README.md"})) == ""
    assert hooks.run("pre-edit", payload(folder, tool_input={})) == ""


def test_pre_compact_does_nothing(sample):
    p, folder = sample
    assert hooks.run("pre-compact", payload(folder, trigger="auto")) == ""


def test_every_hook_is_silent_and_creates_nothing_when_untracked(home, work, monkeypatch):
    monkeypatch.chdir(work)
    for event in ("session-start", "pre-edit", "pre-compact", "session-end"):
        assert hooks.run(event, payload(work, tool_input={"file_path": "x.py"})) == ""
    assert list(work.iterdir()) == [] and not home.exists()


def test_session_end_writes_a_handoff_from_git_state(sample):
    p, folder = sample
    hooks.run("session-start", payload(folder, source="startup"))
    (folder / "src" / "shop" / "cart.py").write_text("def total(items):\n    return 0\n", encoding="utf-8")
    (folder / "notes.txt").write_text("scratch", encoding="utf-8")
    before = len(p.list_nodes(types=["Session"]))
    assert hooks.run("session-end", payload(folder, reason="other")) == ""
    sessions = p.list_nodes(types=["Session"])
    assert len(sessions) == before + 1
    handoff = sessions[-1]
    assert any("2 uncommitted" in x for x in handoff.extra["in_progress"]) and handoff.source_tool == "claude-code"


def test_session_end_respects_confirm_mode(sample):
    p, folder = sample
    p.set_mode("confirm")
    hooks.run("session-start", payload(folder))
    (folder / "src" / "shop" / "cart.py").write_text("changed\n", encoding="utf-8")
    hooks.run("session-end", payload(folder))
    assert p.pending_count() == 1 and not p.list_nodes(types=["Session"])


def test_session_end_skips_when_the_agent_already_handed_off(sample):
    p, folder = sample
    hooks.run("session-start", payload(folder))
    (folder / "src" / "shop" / "cart.py").write_text("changed\n", encoding="utf-8")
    tools.end_session(p, ["did a thing"], [], "next thing")
    n = len(p.list_nodes(types=["Session"]))
    hooks.run("session-end", payload(folder))
    assert len(p.list_nodes(types=["Session"])) == n


def test_session_end_with_nothing_to_report_writes_nothing(sample):
    p, folder = sample
    hooks.run("session-start", payload(folder))
    hooks.run("session-end", payload(folder))
    assert not p.list_nodes(types=["Session"]) and p.pending_count() == 0


def test_session_end_writes_nothing_while_paused(sample):
    p, folder = sample
    hooks.run("session-start", payload(folder))
    (folder / "src" / "shop" / "cart.py").write_text("changed\n", encoding="utf-8")
    p.set_state("paused")
    assert hooks.run("session-end", payload(folder)) == ""
    assert not p.list_nodes(types=["Session"])


def test_hook_command_line_roundtrip(sample, home):
    p, folder = sample
    env = {**os.environ, "BRAIN_HOME": str(home)}
    start = time.time()
    r = subprocess.run([sys.executable, "-m", "brain", "hook", "session-start"], cwd=folder, env=env, capture_output=True,
                       text=True, input=json.dumps({"source": "startup", "session_id": "s9"}))
    assert r.returncode == 0 and "Goal:" in r.stdout
    assert time.time() - start < 10
    edit = subprocess.run([sys.executable, "-m", "brain", "hook", "pre-edit"], cwd=folder, env=env, capture_output=True,
                          text=True, input=json.dumps({"tool_input": {"file_path": "src/shop/checkout.py"}}))
    assert edit.returncode == 0 and "double-charged" in edit.stdout
    empty = folder.parent / "empty"
    empty.mkdir()
    quiet = subprocess.run([sys.executable, "-m", "brain", "hook", "session-start"], cwd=empty, env=env,
                           capture_output=True, text=True)
    assert quiet.returncode == 0 and quiet.stdout == "" and list(empty.iterdir()) == []
