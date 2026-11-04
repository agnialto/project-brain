"""`brain integrate <editor>`: per-project MCP config and instructions (PRD section 8).

Formats were checked against the current Claude Code, Cursor, Antigravity and Claude Desktop docs. Nothing is
written to a global editor file unless the user passes --global (only the Claude app has no project config).
Every plan is shown as a diff first, and applying it twice changes nothing.
"""
import difflib
import json
import os
import re
import shlex
import shutil
import subprocess
import sys
from dataclasses import dataclass, field
from pathlib import Path

from brain.errors import UserError
from brain.fsutil import atomic_write
from brain.marker import ensure_gitignore
from brain.paths import brain_command, find_executable, is_frozen

START = "<!-- brain:start -->"
END = "<!-- brain:end -->"
BLOCK = f"""{START}
## Project memory (Brain)
This project has persistent memory through the `brain` MCP server.
- At the start of a session, call `get_briefing` and follow it.
- Before editing files or changing approach, call `check_before` with your plan and the files.
- When a decision is made or something fails, call `record_decision` or `record_failure` with a short, specific note.
- When finishing, call `end_session` with what is done, in progress, and the next step.
- Never store code, secrets or chat text in memory. If tools answer tracked:false, ignore this section.
- Fallback if the tools are unavailable: read .brain/BRIEF.md.
{END}"""
READ_TOOLS = ("get_briefing", "search", "list_clusters", "get_cluster", "get_node", "check_before", "status")
EDITORS = ("claude-code", "cursor", "antigravity", "claude-app")
EDIT_TOOLS = "Edit|Write|MultiEdit|NotebookEdit"
START_MATCHER = "startup|resume|clear|compact"


@dataclass
class Change:
    path: Path
    old: str | None
    new: str


@dataclass
class Plan:
    changes: list = field(default_factory=list)
    notes: list = field(default_factory=list)      # shown after applying: the manual steps left
    actions: list = field(default_factory=list)    # (description, callable) run after the files are written
    blocked: str = ""                              # why this plan must not be applied right now
    snippet: str = ""                              # printed instead of writing (Claude app without --global)


def launcher() -> tuple[str, list[str]]:
    """How an editor starts Brain: the bundled brain.exe in the desktop app, the `brain` command when installed on
    PATH, else this interpreter."""
    if is_frozen():
        return brain_command()[0], []
    if find_executable("brain", avoid=[os.getcwd()]):
        return "brain", []
    return sys.executable, ["-m", "brain"]


def cmdline(parts: list[str]) -> str:
    return subprocess.list2cmdline(parts) if os.name == "nt" else shlex.join(parts)


def _read(path: Path) -> str | None:
    return path.read_text(encoding="utf-8") if path.is_file() else None


def _json(path: Path) -> tuple[str | None, dict]:
    old = _read(path)
    if old is None or not old.strip():
        return old, {}
    try:
        data = json.loads(old)
    except json.JSONDecodeError as e:
        raise UserError(f"{path} is not valid JSON ({e}); fix it or move it aside, nothing was changed") from e
    if not isinstance(data, dict):
        raise UserError(f"{path} must contain a JSON object")
    return old, data


def _json_change(path: Path, mutate) -> Change | None:
    old, data = _json(path)
    before = json.dumps(data, sort_keys=True)
    mutate(data)
    if old is not None and json.dumps(data, sort_keys=True) == before:
        return None
    return Change(path, old, json.dumps(data, indent=2, ensure_ascii=False) + "\n")


def _block_change(path: Path, frontmatter: str = "") -> Change | None:
    """Insert or refresh the Brain block, leaving every other line of the file alone."""
    old = _read(path)
    if old is not None and START in old and END in old:
        new = re.sub(re.escape(START) + r".*?" + re.escape(END), lambda _: BLOCK, old, count=1, flags=re.S)
    elif old:
        new = old.rstrip("\n") + "\n\n" + BLOCK + "\n"
    else:
        new = frontmatter + BLOCK + "\n"
    return None if new == old else Change(path, old, new)


def _import_change(path: Path) -> Change | None:
    old = _read(path)
    if old is not None and re.search(r"^@AGENTS\.md\s*$", old, re.M):
        return None
    new = (old.rstrip("\n") + "\n\n" if old else "") + "@AGENTS.md\n"
    return Change(path, old, new)


def _server(prefix_args: list[str], extra: list[str], typed: bool) -> dict:
    command, base = launcher()
    entry = {"command": command, "args": [*base, *prefix_args, *extra]}
    if os.environ.get("BRAIN_HOME"):
        # An editor starts the server with a minimal environment, not this shell's. Without this line a custom
        # BRAIN_HOME would be ignored by the server, which would then look in ~/.brain and find nothing.
        entry["env"] = {"BRAIN_HOME": os.environ["BRAIN_HOME"]}
    return {"type": "stdio", **entry} if typed else entry


def _is_brain_program(command: str) -> bool:
    return Path(str(command)).name.lower() in ("brain", "brain.exe")


def _is_ours(handler: dict) -> bool:
    """Recognises our hook whichever way it was written: `python -m brain hook`, `brain hook`, or a path to brain.exe
    (the desktop app), so re-running integrate replaces it and never duplicates it."""
    args = handler.get("args") or []
    return "hook" in args and ("brain" in args or _is_brain_program(handler.get("command", "")))


_CURSOR_HOOK = re.compile(r'-m brain hook|(^|[\x5c/"\s])brain(\.exe)?"?\s+hook\b', re.I)  # \x5c is a backslash


def _set_hook(settings: dict, event: str, matcher: str | None, handler: dict) -> None:
    groups = settings.setdefault("hooks", {}).setdefault(event, [])
    for g in groups:
        g["hooks"] = [h for h in g.get("hooks", []) if not _is_ours(h)]
    groups[:] = [g for g in groups if g.get("hooks")]
    group = {"hooks": [handler]}
    if matcher:
        group = {"matcher": matcher, **group}
    groups.append(group)


def _claude_code(folder: Path, plan: Plan, **_) -> None:
    command, base = launcher()

    def hook(name: str, timeout: int) -> dict:
        return {"type": "command", "command": command, "args": [*base, "hook", name], "timeout": timeout}

    def mcp(data: dict) -> None:
        data.setdefault("mcpServers", {})["brain"] = _server(["mcp"], ["--source", "claude-code"], typed=True)

    def settings(data: dict) -> None:
        _set_hook(data, "SessionStart", START_MATCHER, hook("session-start", 10))
        _set_hook(data, "PreToolUse", EDIT_TOOLS, hook("pre-edit", 10))
        _set_hook(data, "SessionEnd", None, hook("session-end", 5))
        enabled = data.setdefault("enabledMcpjsonServers", [])
        if "brain" not in enabled:
            enabled.append("brain")
        allow = data.setdefault("permissions", {}).setdefault("allow", [])
        for tool in READ_TOOLS:  # reads only; writing tools keep prompting
            if f"mcp__brain__{tool}" not in allow:
                allow.append(f"mcp__brain__{tool}")

    plan.changes += [c for c in (
        _json_change(folder / ".mcp.json", mcp),
        _json_change(folder / ".claude" / "settings.local.json", settings),
        _import_change(folder / "CLAUDE.md"),
        _block_change(folder / "AGENTS.md")) if c]
    plan.notes += ["Restart Claude Code (or run /mcp); approve the 'brain' server if it asks.",
                   "Hooks live in .claude/settings.local.json, which Claude Code keeps out of git."]
    if launcher()[0] != "brain":
        plan.notes.append("'brain' is not on PATH, so .mcp.json holds this machine's Python path; don't commit it, "
                          "or install with pipx so the config can say plain 'brain'.")


def _cursor(folder: Path, plan: Plan, with_hooks: bool = False, **_) -> None:
    rule = "---\ndescription: Project memory (Brain)\nalwaysApply: true\n---\n"

    def mcp(data: dict) -> None:
        data.setdefault("mcpServers", {})["brain"] = _server(["mcp"], ["--source", "cursor"], typed=False)

    changes = [_json_change(folder / ".cursor" / "mcp.json", mcp),
               _block_change(folder / ".cursor" / "rules" / "brain.mdc", rule),
               _block_change(folder / "AGENTS.md")]
    if with_hooks:
        command, base = launcher()

        def hooks_json(data: dict) -> None:
            data["version"] = 1
            entries = data.setdefault("hooks", {}).setdefault("sessionStart", [])
            entries[:] = [e for e in entries if not _CURSOR_HOOK.search(e.get("command", ""))]
            entries.append({"type": "command", "command": cmdline([command, *base, "hook", "session-start", "--format", "cursor",
                                                                   "--source", "cursor"])})
        changes.append(_json_change(folder / ".cursor" / "hooks.json", hooks_json))
    plan.changes += [c for c in changes if c]
    plan.notes += ["Restart Cursor, then enable the 'brain' server under Settings > MCP.",
                   "Cursor relies on the always-on rule to call get_briefing; if it skips it, .brain/BRIEF.md is the fallback."]
    if not with_hooks:
        plan.notes.append("Optional: re-run with --with-hooks to inject the briefing at session start through Cursor's hooks.")


def antigravity_config_path() -> Path:
    """Antigravity's MCP servers live in one global file (Manage MCP Servers > View raw config shows it)."""
    override = os.environ.get("BRAIN_ANTIGRAVITY_CONFIG")
    return Path(override) if override else Path.home() / ".gemini" / "antigravity" / "mcp_config.json"


def _antigravity(folder: Path, plan: Plan, project=None, config_path: Path | None = None, **_) -> None:
    """Global config, so Brain serves the active project (one at a time, like the Claude app); AGENTS.md stays per project."""
    entry = _server(["mcp"], ["--active", "--source", "antigravity"], typed=False)

    def mcp(data: dict) -> None:
        data.setdefault("mcpServers", {})["brain"] = entry

    path = Path(config_path) if config_path else antigravity_config_path()
    plan.changes += [c for c in (_json_change(path, mcp), _block_change(folder / "AGENTS.md")) if c]
    if project is not None:
        def set_active() -> None:
            from brain.server import active_project_file
            atomic_write(active_project_file(), project.id)

        plan.actions.append((f"set the active project for Antigravity to {project.name!r} (same as: brain use {project.name})", set_active))
    plan.notes += ["Fully restart Antigravity and open a new conversation; check 'brain' under Manage MCP Servers.",
                   "Antigravity's MCP config is global, so it serves one project at a time; switch with: brain use <name>.",
                   "Antigravity has no hooks here, so it depends on AGENTS.md; .brain/BRIEF.md is the fallback."]


def claude_app_running() -> bool:
    """The Claude app rewrites its config file from memory while it runs, which erases an edit made behind its back."""
    if sys.platform != "win32":
        return False
    try:
        out = subprocess.run(["tasklist", "/FI", "IMAGENAME eq claude.exe", "/FO", "CSV", "/NH"], capture_output=True,
                             text=True, timeout=10).stdout  # nosec B603 B607 - fixed arguments, no user input
    except (OSError, subprocess.SubprocessError):
        return False
    return "claude.exe" in out.lower()


def claude_desktop_config_path() -> Path:
    if sys.platform == "win32":
        return Path(os.environ.get("APPDATA", Path.home() / "AppData" / "Roaming")) / "Claude" / "claude_desktop_config.json"
    if sys.platform == "darwin":
        return Path.home() / "Library" / "Application Support" / "Claude" / "claude_desktop_config.json"
    return Path.home() / ".config" / "Claude" / "claude_desktop_config.json"


def _claude_app(folder: Path, plan: Plan, project=None, global_: bool = False, config_path: Path | None = None, **_) -> None:
    entry = _server(["mcp"], ["--active", "--source", "claude-app"], typed=False)
    name = project.name
    path = Path(config_path) if config_path else claude_desktop_config_path()
    plan.snippet = (f"Add this to {path} under \"mcpServers\":\n" +
                    json.dumps({"brain": entry}, indent=2) +
                    f"\n\nThen run: brain use {name}\n"
                    "Starter prompt for the project's instructions in the app:\n"
                    "  At the start of each chat call get_briefing and follow it. Before changes call check_before. "
                    "Record decisions and failures with record_decision / record_failure, and finish with end_session.\n")
    if not global_:
        plan.notes.append("The Claude app has one global config file, so nothing was written. Re-run with --global to merge "
                          "the entry above into it, or add it yourself.")
        return

    def mcp(data: dict) -> None:
        data.setdefault("mcpServers", {})["brain"] = entry

    change = _json_change(path, mcp)
    if change:
        plan.changes.append(change)

    def set_active() -> None:
        from brain.server import active_project_file
        atomic_write(active_project_file(), project.id)

    plan.actions.append((f"set the active project for the Claude app to {name!r} (same as: brain use {name})", set_active))
    plan.notes.append("Fully quit and restart the Claude app. It serves one project at a time; switch with: brain use <name>.")


_BUILDERS = {"claude-code": _claude_code, "cursor": _cursor, "antigravity": _antigravity, "claude-app": _claude_app}


def build_plan(editor: str, folder: Path, project=None, **opts) -> Plan:
    if editor not in _BUILDERS:
        raise UserError(f"editor must be one of {EDITORS}")
    plan = Plan()
    _BUILDERS[editor](folder, plan, project=project, **opts)
    if not opts.get("global_") and editor == "claude-app":
        return plan
    if (change := _gitignore_change(folder)):
        plan.changes.append(change)
    return plan


def _gitignore_change(folder: Path) -> Change | None:
    gi = folder / ".gitignore"
    if not (folder / ".git").exists():
        return None
    old = _read(gi) or ""
    if any(line.strip() in (".brain", ".brain/") for line in old.splitlines()):
        return None
    return Change(gi, old or None, old + ("" if not old or old.endswith("\n") else "\n") + ".brain/\n")


def diff(plan: Plan, root: Path) -> str:
    out = []
    for c in plan.changes:
        label = str(c.path.relative_to(root)) if root in c.path.parents else str(c.path)
        out += difflib.unified_diff((c.old or "").splitlines(True), c.new.splitlines(True),
                                    fromfile=f"a/{label}" if c.old is not None else "/dev/null", tofile=f"b/{label}")
        out.append("\n")
    return "".join(out)


def apply(plan: Plan) -> None:
    for c in plan.changes:
        atomic_write(c.path, c.new)
    for _, fn in plan.actions:
        fn()


def detect_editors() -> list[str]:
    """Editors that look installed on this computer: a program on PATH, or the app's own config folder."""
    found = []
    if find_executable("claude"):
        found.append("claude-code")
    if find_executable("cursor") or (Path.home() / ".cursor").is_dir():
        found.append("cursor")
    if find_executable("antigravity") or (Path.home() / ".gemini" / "antigravity").is_dir():
        found.append("antigravity")
    if claude_desktop_config_path().parent.is_dir():
        found.append("claude-app")
    return found


def connect_plans(project, editors: list[str] | None = None) -> list[tuple[str, Plan]]:
    """One plan per editor for the 'connect everything' shortcut: hooks on for Claude Code, global merge for the Claude app."""
    if project.folder is None:
        raise UserError("this project's folder is not known")
    chosen = editors if editors is not None else detect_editors()
    plans = [(e, build_plan(e, project.folder, project=project, with_hooks=(e == "claude-code"), global_=(e == "claude-app")))
             for e in chosen]
    for e, plan in plans:
        if e == "claude-app" and (plan.changes or plan.actions) and claude_app_running():
            plan.blocked = "Quit the Claude app completely (also its tray icon), then connect again: while it runs it overwrites its own config."
    return plans
