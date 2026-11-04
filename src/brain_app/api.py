"""The bridge the app window calls (pywebview's `window.pywebview.api`).

Every method is a thin wrapper over a function the CLI already uses, so the app and `brain` cannot disagree. Each call
names one project and opens only that one (R3). Methods never raise into JavaScript: they return {"ok": True, ...} or
{"ok": False, "error": "..."}. Management actions live here, in-process, and are deliberately not HTTP endpoints, so
the viewer's web API stays read-and-review only.
"""
import functools
import importlib.util
import json
import os
import re
import sys
from contextlib import contextmanager
from pathlib import Path

from brain import (__version__, backup, chatbridge, checks, exports, integrate, interview, onboarding, projects, review, staging,
                   summary)
from brain.errors import BrainError, UserError
from brain.marker import marker_in
from brain.paths import brain_home, find_executable, is_frozen
from brain.project import MODES, Project
from brain.registry import Registry
from brain.viewer import ITEM_ID_RE

from . import autostart

PROJECT_ID = re.compile(r"^[A-Za-z0-9_.-]{1,80}$")
EDITOR_CONFIGS = (("claude-code", ".mcp.json"), ("cursor", ".cursor/mcp.json"), ("antigravity", ".agents/mcp_config.json"))


def _safe(fn):
    """Turn every outcome into a plain, JSON-friendly dict."""
    @functools.wraps(fn)
    def wrapper(self, *args, **kwargs):
        try:
            return {"ok": True, **(fn(self, *args, **kwargs) or {})}
        except BrainError as e:
            return {"ok": False, "error": str(e), "code": e.exit_code}
        except Exception as e:  # a bug must reach the screen as a message, never as a frozen window
            return {"ok": False, "error": f"{type(e).__name__}: {e}", "code": 1}
    return wrapper


def _folder(path) -> Path:
    if not isinstance(path, str) or not path.strip():
        raise UserError("choose a folder")
    folder = Path(path)
    if not folder.is_dir():
        raise UserError(f"{path} is not a folder")
    return folder.resolve()


def _row(project_id) -> dict:
    if not isinstance(project_id, str) or not PROJECT_ID.match(project_id):
        raise UserError("not a project id")
    reg = Registry.open(brain_home())
    row = reg.get(project_id) if reg else None
    if reg:
        reg.close()
    if row is None or row["id"] != project_id:
        raise UserError("unknown project")
    return row


def _folder_of(row: dict) -> Path | None:
    return next((Path(p) for p in row["paths"] if marker_in(Path(p)).is_file()), None)


@contextmanager
def _project(project_id):
    row = _row(project_id)
    project = Project(brain_home(), row["id"], _folder_of(row))
    try:
        yield project
    finally:
        project.close()


def _brief(project: Project) -> dict:
    return {"id": project.id, "name": project.name, "state": project.state, "mode": project.mode,
            "folder": str(project.folder) if project.folder else None}


class AppApi:
    def __init__(self):
        self._window = None

    def _attach(self, window) -> None:
        self._window = window

    # ---- projects ---------------------------------------------------------------------------------------------------------
    @_safe
    def list_projects(self):
        reg = Registry.open(brain_home())  # nothing is created if there is no registry yet
        rows = reg.list() if reg else []
        if reg:
            reg.close()
        out = []
        for row in rows:
            item = {"id": row["id"], "name": row["name"], "state": row["state"], "folder": None, "problem": None}
            try:
                with _project(row["id"]) as project:
                    item.update(_brief(project), nodes=project.counts()["nodes"], pending=summary.review_count(project))
            except Exception as e:
                item["problem"] = str(e) or type(e).__name__
            out.append(item)
        return {"projects": out}

    @_safe
    def inspect_folder(self, path):
        check = projects.inspect(_folder(path))
        return {"folder": str(check.folder), "name": check.name, "needs_choice": check.needs_choice,
                "ignored": check.ignored,
                "rows": [{"id": r["id"], "name": r["name"], "paths": r["paths"]} for r in check.rows]}

    @_safe
    def create_project(self, path, name, link_id=None, new=False):
        """Create a project and run the free scan (the first half of `brain init`). Never guesses: a folder that
        matches an existing project needs an explicit link or new."""
        folder = _folder(path)
        check = projects.inspect(folder)
        if check.needs_choice and not new:
            if not link_id:
                raise UserError("this folder matches an existing project: choose to link it to that project or to create a new one")
            row = next((r for r in check.rows if r["id"] == link_id), None)
            if row is None:
                raise UserError("that project does not match this folder")
            projects.link(folder, row)
            with _project(row["id"]) as project:
                return {"linked": True, "project": _brief(project)}
        name = (name or "").strip() or folder.name
        project = projects.create(folder, name)
        try:
            log: list[str] = []
            onboarding.start(project, folder, onboarding.DEFAULT_CAP, lambda _prompt: "y", True, None, out=log.append)
            return {"linked": False, "project": _brief(project), "items": len(staging.items(project)), "log": log}
        finally:
            project.close()

    @_safe
    def interview_questions(self, project_id):
        with _project(project_id) as project:
            return {"questions": interview.questions(project)}

    @_safe
    def interview_answer(self, project_id, answers):
        if not isinstance(answers, dict):
            raise UserError("answers must be a set of question ids and answers")
        with _project(project_id) as project:
            return {"created": interview.apply(project, answers)}

    @_safe
    def review_items(self, project_id):
        with _project(project_id) as project:
            items = review.list_items(project)
            return {"state": project.state, "items": items,
                    "undecided": sum(1 for i in items if i["decision"] != "approved")}

    @_safe
    def review_decide(self, project_id, item_id, action, title=None, summary_text=None):
        if not isinstance(item_id, str) or not ITEM_ID_RE.match(item_id):
            raise UserError("not a valid item id")
        if action not in ("approve", "reject", "edit"):
            raise UserError("action must be approve, reject or edit")
        with _project(project_id) as project:
            if action == "approve":
                review.approve(project, item_id)
            elif action == "reject":
                review.reject(project, item_id)
            else:
                review.edit(project, item_id, title, summary_text)
            return {"project": _brief(project), "stats": summary.project_stats(project)}

    @_safe
    def commit(self, project_id):
        with _project(project_id) as project:
            result = staging.commit(project)
            return {**result, "project": _brief(project)}

    # ---- editors ----------------------------------------------------------------------------------------------------------
    def _plan(self, project: Project, editor, with_hooks, global_, config_path):
        if project.folder is None:
            raise UserError("this project's folder is not known; open the project's folder once with `brain status`")
        return integrate.build_plan(editor, project.folder, project=project, with_hooks=bool(with_hooks),
                                    global_=bool(global_), config_path=Path(config_path) if config_path else None)

    @_safe
    def plan_integration(self, project_id, editor, with_hooks=False, global_=False, config_path=None):
        with _project(project_id) as project:
            plan = self._plan(project, editor, with_hooks, global_, config_path)
            return {"editor": editor, "diff": integrate.diff(plan, project.folder.resolve()), "snippet": plan.snippet,
                    "notes": plan.notes, "actions": [what for what, _ in plan.actions],
                    "changes": [{"path": str(c.path), "created": c.old is None} for c in plan.changes]}

    @_safe
    def apply_integration(self, project_id, editor, with_hooks=False, global_=False, config_path=None):
        """Re-plans on the spot, so what is written is what the current files need, never a stale preview."""
        with _project(project_id) as project:
            plan = self._plan(project, editor, with_hooks, global_, config_path)
            if not plan.changes and not plan.actions:
                note = "the Claude app has one global config file: nothing was written" if plan.snippet else f"already up to date for {editor}"
                return {"written": [], "message": note, "notes": plan.notes}
            if editor == "claude-app" and not config_path and integrate.claude_app_running():
                raise UserError("Quit the Claude app completely (also its tray icon) first: while it runs it overwrites its own config.")
            integrate.apply(plan)
            return {"written": [str(c.path) for c in plan.changes], "message": f"connected {editor}", "notes": plan.notes}

    @_safe
    def connect_all(self, project_id, editors=None, apply=False):
        """The one-click shortcut: connect every editor found here. apply=False only reports what would change."""
        with _project(project_id) as project:
            plans = integrate.connect_plans(project, editors)
            rows = [{"editor": e, "changes": [str(c.path) for c in p.changes], "actions": [w for w, _ in p.actions],
                     "notes": p.notes, "up_to_date": not (p.changes or p.actions), "blocked": p.blocked} for e, p in plans]
            if apply:
                for _e, p in plans:
                    if (p.changes or p.actions) and not p.blocked:
                        integrate.apply(p)
            return {"editors": rows, "applied": bool(apply), "found": [e for e, _ in plans]}

    # ---- folders and backups -------------------------------------------------------------------------------------------------
    @_safe
    def add_folder(self, project_id, path, scan=True):
        folder = _folder(path)
        with _project(project_id) as project:
            return projects.add_folder(project, folder, scan=bool(scan))

    @_safe
    def project_folders(self, project_id):
        row = _row(project_id)
        return {"folders": [{"path": p, "exists": Path(p).is_dir(), "linked": marker_in(Path(p)).is_file()} for p in row["paths"]]}

    @_safe
    def backup_list(self):
        last = backup.latest_time()
        return {"backups": backup.list_backups(), "folder": str(backup.backups_dir()),
                "last": last.isoformat() if last else None, "due": backup.is_due()}

    @_safe
    def backup_now(self):
        return {"name": backup.create(reason="manual").name}

    @_safe
    def backup_restore(self, name, project_ids=None, replace=False):
        if not isinstance(name, str) or "/" in name or "\\" in name:
            raise UserError("choose a backup from the list")
        return backup.restore(name, project_ids=project_ids or None, replace=bool(replace))

    @_safe
    def open_backup_folder(self):
        folder = backup.backups_dir()
        if not folder.is_dir():
            raise UserError("no backups yet")
        os.startfile(folder)  # nosec B606 - a folder we resolved ourselves; Windows only
        return {}

    # ---- chat windows without tools -----------------------------------------------------------------------------------------------
    @_safe
    def chat_prompt(self, project_id):
        with _project(project_id) as project:
            return {"text": chatbridge.prompt(project)}

    @_safe
    def chat_capture(self, project_id, text):
        if not isinstance(text, str) or not text.strip():
            raise UserError("paste the chat's BRAIN NOTES block first")
        with _project(project_id) as project:
            return chatbridge.capture(project, text)

    @_safe
    def use_project(self, project_id):
        """Pick the project the Claude app serves (same as `brain use <name>`)."""
        from brain.server import active_project_file
        from brain.fsutil import atomic_write

        with _project(project_id) as project:
            atomic_write(active_project_file(), project.id)
            return {"project": _brief(project)}

    # ---- state ------------------------------------------------------------------------------------------------------------
    @_safe
    def set_state(self, project_id, state):
        with _project(project_id) as project:
            if state not in ("paused", "active"):
                raise UserError("a project can be paused or resumed here; onboarding ends only by approving the draft")
            if project.state == "onboarding":
                raise UserError("approve the draft first: this project is still in onboarding")
            if project.state != state:
                project.set_state(state)
            return {"project": _brief(project)}

    @_safe
    def set_mode(self, project_id, mode):
        with _project(project_id) as project:
            project.set_mode(mode)  # raises for anything but confirm or auto
            return {"project": _brief(project), "modes": list(MODES)}

    @_safe
    def export(self, project_id, fmt, out, force=False):
        if fmt not in ("json", "md") or not isinstance(out, str) or not out.strip():
            raise UserError("choose json or md and a place to write it")
        with _project(project_id) as project:
            (exports.write_json if fmt == "json" else exports.write_md)(project, Path(out), bool(force))
            return {"path": out}

    @_safe
    def forget(self, project_id, typed_name):
        """The same safeguard as `brain forget`: the project's own name, typed exactly."""
        with _project(project_id) as project:
            if not isinstance(typed_name, str) or typed_name != project.name:
                raise UserError("type the project's name exactly to confirm; nothing was deleted")
            reg = Registry.open(brain_home())
            try:
                project.forget(reg)
            finally:
                if reg:
                    reg.close()
        return {}

    @_safe
    def doctor(self, project_id):
        with _project(project_id) as project:
            return {"report": checks.report(project)}

    # ---- health and settings --------------------------------------------------------------------------------------------------
    @staticmethod
    def _program_exists(command: str) -> bool:
        if os.path.isabs(command):
            return Path(command).is_file()
        return find_executable(command) is not None

    @_safe
    def health(self):
        """Things the person can fix with one click: editor configs that point at a program that is gone."""
        reg = Registry.open(brain_home())
        rows = reg.list() if reg else []
        if reg:
            reg.close()
        problems = []
        for row in rows:
            folder = _folder_of(row)
            if folder is None:
                problems.append({"project_id": row["id"], "project": row["name"], "problem": "its folder cannot be found",
                                 "fix": "relink", "file": None})
                continue
            for editor, rel in EDITOR_CONFIGS:
                config = integrate.antigravity_config_path() if editor == "antigravity" else folder / rel
                if not config.is_file():
                    continue
                try:
                    entry = json.loads(config.read_text(encoding="utf-8")).get("mcpServers", {}).get("brain")
                except (OSError, ValueError):
                    continue
                if entry and not self._program_exists(str(entry.get("command", ""))):
                    problems.append({"project_id": row["id"], "project": row["name"], "editor": editor,
                                     "file": str(config), "command": entry.get("command"),
                                     "problem": "the program it starts no longer exists", "fix": "reconnect"})
            try:
                with _project(row["id"]) as project:
                    if project.vector_kind == "lance" and importlib.util.find_spec("lancedb") is None:
                        problems.append({"project_id": row["id"], "project": row["name"], "file": None,
                                         "problem": "its search index uses LanceDB, which this install does not include",
                                         "fix": "rebuild"})
            except Exception:  # nosec B110 - an unreadable project is reported by Projects, not here
                pass
        return {"problems": problems, "checked": len(rows)}

    @_safe
    def get_settings(self):
        return {"version": __version__, "data_dir": str(brain_home()), "autostart": autostart.is_enabled(),
                "frozen": is_frozen(), "python": sys.version.split()[0]}

    @_safe
    def set_autostart(self, enabled):
        if not is_frozen():
            raise UserError("start with Windows is available in the installed app")
        if enabled:
            autostart.enable(sys.executable)
        else:
            autostart.disable()
        return {"autostart": autostart.is_enabled()}

    @_safe
    def pick_folder(self):
        if self._window is None:
            raise UserError("no window to show a folder picker in")
        import webview

        chosen = self._window.create_file_dialog(webview.FOLDER_DIALOG)
        return {"path": chosen[0] if chosen else None}

    @_safe
    def pick_save_path(self, suggested):
        if self._window is None:
            raise UserError("no window to show a save dialog in")
        import webview

        chosen = self._window.create_file_dialog(webview.SAVE_DIALOG, save_filename=str(suggested or "export.json"))
        return {"path": (chosen if isinstance(chosen, str) else chosen[0]) if chosen else None}

    @_safe
    def open_data_folder(self):
        folder = brain_home()
        if not folder.is_dir():
            raise UserError("nothing is stored yet")
        os.startfile(folder)  # nosec B606 - a folder we resolved ourselves; Windows only, which is where the app runs
        return {}
