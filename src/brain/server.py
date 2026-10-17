"""MCP server over stdio. One process serves exactly one project at a time (R3).

The project is resolved from the working directory's nearest marker, or from an explicit --project / --active
choice. A folder with no marker never attaches to anything (R1).
"""
import functools
import json
import subprocess
import sys
import threading
import time
from pathlib import Path

from mcp.server import MCPServer

from brain import tools
from brain.errors import UserError
from brain.marker import find_marker, read_marker
from brain.paths import brain_command, brain_home
from brain.project import Project
from brain.registry import Registry

TOOL_NAMES = ("get_briefing", "search", "list_clusters", "get_cluster", "get_node", "check_before", "status",
              "record_decision", "record_failure", "update_task", "end_session")
ACTIVE_FILE = "active_project"  # written by `brain use`; only read when the server is started with --active
MAX_TOUCHED = 50
IDLE_MINUTES = 30       # default quiet time before maintenance (meta.toml idle_minutes overrides it)
MAINTENANCE_TIMEOUT = 900
SOON_SECONDS = 2        # maintenance shortly after end_session
POLL_SECONDS = 30       # how often the idle timer looks


def active_project_file() -> Path:
    return brain_home() / ACTIVE_FILE


class Router:
    """Finds the project for each call. Cheap: one marker walk, and the Project object is reused while it matches."""

    def __init__(self, project_arg: str | None = None, use_active: bool = False, source: str = "claude-code"):
        self.project_arg = project_arg
        self.use_active = use_active
        self.source = source
        self.touched: list[str] = []
        self.lock = threading.RLock()
        self._project: Project | None = None
        self.soon_at: float | None = None   # maintenance due shortly after an end_session
        self.idle_at: float | None = None   # maintenance due once writes have been quiet for idle_minutes

    def _wanted_id(self) -> tuple[str, Path | None] | None:
        if self.project_arg or self.use_active:
            reg = Registry.open(brain_home())
            if reg is None:
                return None
            try:
                ident = self.project_arg
                if self.use_active:
                    f = active_project_file()
                    ident = f.read_text(encoding="utf-8").strip() if f.is_file() else None
                row = reg.get(ident) if ident else None
            finally:
                reg.close()
            return (row["id"], Path(row["paths"][0]) if row["paths"] else None) if row else None
        marker = find_marker(Path.cwd())
        if marker is None:
            return None
        return read_marker(marker)["id"], marker.parent.parent

    def current(self) -> Project | None:
        try:
            wanted = self._wanted_id()
        except UserError:
            wanted = None
        if wanted is None:
            self._drop()
            return None
        pid, folder = wanted
        if self._project is None or self._project.id != pid:
            self._drop()
            self.touched.clear()
            try:
                self._project = Project(brain_home(), pid, folder)
            except UserError:
                self._project = None
        elif not (self._project.dir / "meta.toml").is_file():
            self._drop()
        return self._project

    def _drop(self) -> None:
        if self._project is not None:
            self._project.close()
        self._project = None

    def note_write(self, answer: str, soon: bool = False, now: float | None = None) -> None:
        """A write tool answered. If it changed the graph (not just queued a note) schedule the worker."""
        try:
            data = json.loads(answer)
        except ValueError:
            return
        if not data.get("ok") or data.get("queued"):
            return
        now = time.time() if now is None else now
        project = self.current()
        minutes = project.meta.get("idle_minutes", IDLE_MINUTES) if project else IDLE_MINUTES
        self.idle_at = now + minutes * 60
        if soon:
            self.soon_at = now + SOON_SECONDS

    def run_due_maintenance(self, now: float | None = None) -> bool:
        """Run the worker if a timer is due. True when it ran. Safe to call from a timer thread."""
        now = time.time() if now is None else now
        due = (self.soon_at is not None and now >= self.soon_at) or (self.idle_at is not None and now >= self.idle_at)
        if not due:
            return False
        with self.lock:
            self.soon_at = self.idle_at = None
            project = self.current()
            if project is None:
                return False
            pid, folder = project.id, project.folder
        # Maintenance runs in its own process: the worker (numpy, igraph, clustering) never sits in this server's
        # memory, which keeps the idle footprint inside the 150 MB target. Its stdin and stdout are closed off
        # because this process's stdio is the MCP protocol.
        try:
            done = subprocess.run([*brain_command(), "maintain", "--project-id", pid],
                                  cwd=str(folder) if folder and Path(folder).is_dir() else None,
                                  stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE,
                                  timeout=MAINTENANCE_TIMEOUT)
        except (OSError, subprocess.SubprocessError) as e:  # a failed run must never take the server down
            print(f"brain: maintenance could not run: {e}", file=sys.stderr)
            return False
        if done.returncode != 0:
            print(f"brain: maintenance failed: {done.stderr.decode('utf-8', 'replace')[-300:]}", file=sys.stderr)
            return False
        return True

    def start_idle_thread(self) -> None:
        def loop() -> None:
            while True:
                time.sleep(POLL_SECONDS)
                self.run_due_maintenance()
        threading.Thread(target=loop, name="brain-idle", daemon=True).start()

    def touch(self, files: list[str] | None) -> None:
        for f in files or []:
            if f not in self.touched:
                self.touched.append(f)
        del self.touched[:-MAX_TOUCHED]


def create_server(router: Router) -> MCPServer:
    server = MCPServer("brain")
    src = router.source

    class _Serial:
        """Same as server.tool, but every call holds the router lock (one store, one call at a time)."""

        def tool(self, **kw):
            register = server.tool(**kw)

            def deco(fn):
                @functools.wraps(fn)
                def locked(*a, **k):
                    with router.lock:
                        return fn(*a, **k)
                register(locked)
                return fn
            return deco

    server_tool = _Serial()

    @server_tool.tool(name="get_briefing", description="L0 project briefing (<=600 tokens). Call first each session.")
    def get_briefing() -> str:
        return tools.get_briefing(router.current())

    @server_tool.tool(name="search", description="Search current project memory. Returns capped summaries.")
    def search(query: str, kinds: list[str] | None = None, k: int = 5, include_history: bool = False) -> str:
        return tools.search(router.current(), query, kinds, k, include_history, list(router.touched))

    @server_tool.tool(name="list_clusters", description="Topic cluster cards (one line each).")
    def list_clusters() -> str:
        return tools.list_clusters(router.current())

    @server_tool.tool(name="get_cluster", description="Nodes inside one cluster.")
    def get_cluster(cluster_id: str) -> str:
        return tools.get_cluster(router.current(), cluster_id)

    @server_tool.tool(name="get_node", description="One node in full; expand adds evidence pointers.")
    def get_node(id: str, expand: bool = False) -> str:
        return tools.get_node(router.current(), id, expand)

    @server_tool.tool(name="check_before", description="Known failures/constraints for a planned change. Call before editing.")
    def check_before(plan: str, files: list[str] | None = None) -> str:
        router.touch(files)
        return tools.check_before(router.current(), plan, files)

    @server_tool.tool(name="status", description="Project state, capture mode, counts, pending notes.")
    def status() -> str:
        return tools.status(router.current())

    @server_tool.tool(name="record_decision", description="Store a decision (kind=constraint for a rule) with its reason.")
    def record_decision(title: str, choice: str, reason: str, alternatives: list[str] | None = None,
                        files: list[str] | None = None, components: list[str] | None = None,
                        supersedes: str | None = None, kind: str = "decision") -> str:
        router.touch(files)
        answer = tools.record_decision(router.current(), title, choice, reason, alternatives, files, components,
                                       supersedes, kind, src)
        router.note_write(answer)
        return answer

    @server_tool.tool(name="record_failure", description="Store something that failed or did not work.")
    def record_failure(title: str, tried: str, symptom: str, root_cause: str | None = None, fix: str | None = None,
                       files: list[str] | None = None, components: list[str] | None = None,
                       severity: str = "medium") -> str:
        router.touch(files)
        answer = tools.record_failure(router.current(), title, tried, symptom, root_cause, fix, files, components,
                                      severity, src)
        router.note_write(answer)
        return answer

    @server_tool.tool(name="update_task", description="Create or update a task and its next step.")
    def update_task(title: str, state: str, next_step: str | None = None) -> str:
        answer = tools.update_task(router.current(), title, state, next_step, src)
        router.note_write(answer)
        return answer

    @server_tool.tool(name="end_session", description="Store the handoff: done, in progress, next step.")
    def end_session(done: list[str], in_progress: list[str], next_step: str, gotchas: list[str] | None = None) -> str:
        answer = tools.end_session(router.current(), done, in_progress, next_step, gotchas, src)
        router.note_write(answer, soon=True)
        return answer

    return server


def run_stdio(router: Router) -> None:
    router.start_idle_thread()
    create_server(router).run("stdio")
