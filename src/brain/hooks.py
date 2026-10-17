"""`brain hook <event>`: thin entry points that editors run automatically (PRD section 8).

Every hook starts by finding the project marker and returns "" when there is none, so untracked folders stay
invisible (R1). Hooks never raise a rule error at the editor: a refused write is simply not made.

Verified against the Claude Code hooks docs: PreCompact output cannot reach the model, so the briefing is
re-added through SessionStart with source "compact" instead. SessionEnd output is discarded and its default
timeout is 1.5 s, so the handoff there is a quick local write.
"""
import json
import os
from pathlib import Path

from brain import activity, brief, pending, tools
from brain.errors import BrainError
from brain.fsutil import atomic_write
from brain.models import now_iso
from brain.project import Project
from brain.scan import _git
from brain.tokens import count_tokens

STATE_FILE = "hook_state.json"
MAX_SESSIONS = 20
MAX_LISTED_FILES = 5


def _payload_cwd(data: dict, cwd: Path | None) -> Path:
    if cwd:
        return Path(cwd)
    if data.get("cwd"):
        return Path(data["cwd"])
    roots = data.get("workspace_roots")  # Cursor
    if roots:
        return Path(roots[0])
    return Path(os.getcwd())


def _state(project) -> dict:
    path = project.dir / STATE_FILE
    try:
        return json.loads(path.read_text(encoding="utf-8")) if path.is_file() else {}
    except json.JSONDecodeError:
        return {}


def _remember_start(project, session_id: str | None) -> None:
    if not session_id:
        return
    state = _state(project)
    head = (_git(project.folder, "rev-parse", "HEAD") or "").strip() if project.folder else ""
    state[session_id] = {"at": now_iso(), "head": head or None}  # HEAD, not a clock: "commits since" must be exact
    for old in sorted(state, key=lambda k: state[k]["at"])[:-MAX_SESSIONS] if len(state) > MAX_SESSIONS else []:
        state.pop(old)
    atomic_write(project.dir / STATE_FILE, json.dumps(state))


def _session_start(project, data: dict, fmt: str) -> str:
    _remember_start(project, data.get("session_id") or data.get("conversation_id"))
    if project.state == "onboarding":
        text = "Brain: this project is in onboarding. Memory writes are off until the human runs `brain review`."
    else:
        _, kept, _ = brief.build_l0(project, project.meta["caps"]["l0"])
        text = ("Project memory (Brain) briefing:\n" + "\n".join(kept) +
                "\nBefore editing call check_before; when finishing call end_session.")
    return json.dumps({"additional_context": text}) if fmt == "cursor" else text


def _relative(project, raw: str) -> str | None:
    """Project-relative posix path, or None for a file outside the project."""
    p = Path(raw)
    if p.is_absolute() and project.folder is not None:
        try:
            return p.resolve().relative_to(project.folder.resolve()).as_posix()
        except ValueError:
            return None
    posix = raw.replace("\\", "/")
    return posix[2:] if posix.startswith("./") else posix


def _pre_edit(project, data: dict, path_arg: str | None) -> str:
    tool_input = data.get("tool_input") or {}
    raw = tool_input.get("file_path") or tool_input.get("notebook_path") or path_arg
    rel = _relative(project, raw) if raw else None
    if not rel:
        return ""
    answer = json.loads(tools.check_before(project, f"edit {rel}", [rel], use_plan=False))
    items = answer.get("items") or []
    if not items:
        return ""
    lines = [f"- {i['type']}: {i['title']} - {i['summary']}" + (f" (fix: {i['fix']})" if i.get("fix") else "") for i in items]
    text = (f"Brain: known issues linked to {rel}. Do not repeat these approaches:\n" + "\n".join(lines) +
            "\nCall check_before for details.")
    return json.dumps({"hookSpecificOutput": {"hookEventName": "PreToolUse", "additionalContext": text}})


def _handed_off_since(project, since: str) -> bool:
    if any(s.created_at >= since for s in project.list_nodes(types=["Session"])):
        return True
    for item_id in pending.ids(project):
        node = pending.load(project, item_id)[0]
        if node.type == "Session" and node.created_at >= since:
            return True
    return False


def _session_end(project, data: dict, source: str) -> str:
    """If the agent never called end_session, record a minimal handoff from git state."""
    if project.state != "active" or project.folder is None:
        return ""
    entry = _state(project).get(data.get("session_id") or data.get("conversation_id") or "")
    if _handed_off_since(project, entry["at"] if entry else now_iso()):
        return ""
    porcelain = (_git(project.folder, "status", "--porcelain") or "").splitlines()
    done = []
    if entry:  # commits made during this session; without a start record only uncommitted work is reported
        span = f"{entry['head']}..HEAD" if entry.get("head") else "HEAD"
        log = _git(project.folder, "log", span, "--format=%s", "-n", "5") or ""
        done = [l for l in log.splitlines() if l.strip()]
    if not porcelain and not done:
        return ""
    in_progress = []
    if porcelain:
        names = [l[3:].strip() for l in porcelain[:MAX_LISTED_FILES]]
        more = f" and {len(porcelain) - MAX_LISTED_FILES} more" if len(porcelain) > MAX_LISTED_FILES else ""
        in_progress.append(f"{len(porcelain)} uncommitted files: {', '.join(names)}{more}")
    tools.end_session(project, done, in_progress, "Review git status and continue where the last session stopped", [],
                      source, title="Handoff from git state")
    return ""


def run(event: str, data: dict | None = None, path_arg: str | None = None, fmt: str = "claude",
        cwd: Path | None = None, source: str = "claude-code") -> str:
    data = data or {}
    try:
        project = Project.open_from_cwd(_payload_cwd(data, cwd))
    except BrainError:
        return ""
    if project is None:
        return ""
    activity.log(project, "hook", name=event)
    try:
        if event == "session-start":
            return _session_start(project, data, fmt)
        if event == "pre-edit":
            return _pre_edit(project, data, path_arg)
        if event == "session-end":
            return _session_end(project, data, source)
        return ""  # pre-compact: Claude Code cannot add context there; SessionStart(compact) does the job
    except BrainError:
        return ""
    finally:
        project.close()
