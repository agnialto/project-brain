"""L0 briefing (PRD section 6) and BRIEF.md.

Lines are produced in priority order: goal, task, constraints, failures, handoff. The budget gate keeps
lines from the front, so overflow is dropped from the bottom upward and the goal is never dropped.
"""
from datetime import datetime, timezone
from pathlib import Path

from brain.envelope import fit
from brain.fsutil import atomic_write
from brain.models import Node
from brain.tokens import count_tokens, truncate_to_tokens

L0_STATUSES = ("confirmed", "scanned")  # inferred never reaches L0 (R6)
SEVERITY = {"low": 1, "medium": 2, "high": 3, "critical": 4}
MAX_FAILURES = 5
MAX_LINES = 150
HANDOFF_CAP = 150
_TASK_ORDER = {"doing": 0, "todo": 1, "blocked": 2}


def _days_old(node: Node) -> float:
    stamp = node.last_accessed or node.created_at
    try:
        then = datetime.strptime(stamp, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc)
    except (TypeError, ValueError):
        return 365.0
    return max(0.0, (datetime.now(timezone.utc) - then).total_seconds() / 86400)


def current_task(project) -> Node | None:
    tasks = [t for t in project.list_nodes(types=["Task"]) if t.extra.get("state", "todo") in _TASK_ORDER]
    tasks.sort(key=lambda t: (_TASK_ORDER[t.extra.get("state", "todo")], _inverse(t.created_at), t.id))
    return tasks[0] if tasks else None


def _inverse(stamp: str) -> list:
    return [-ord(c) for c in stamp]  # newest first when sorting ascending


def _failure_rank(touches: dict, task: Node | None, failure: Node) -> float:
    mine = touches.get(task.id, set()) if task is not None else set()
    linked = 1.0 if mine & touches.get(failure.id, set()) else 0.0
    sev = SEVERITY.get(failure.extra.get("severity", "medium"), 2) / 4
    recency = 1 / (1 + _days_old(failure) / 30)
    return 0.5 * sev + 0.3 * linked + 0.2 * recency


def _handoff_line(session: Node) -> str:
    x = session.extra
    parts = [f"done {'; '.join(x.get('done', []))}" if x.get("done") else "",
             f"in progress {'; '.join(x.get('in_progress', []))}" if x.get("in_progress") else "",
             f"next {x['next_step']}" if x.get("next_step") else "",
             f"gotchas {'; '.join(x.get('gotchas', []))}" if x.get("gotchas") else ""]
    line = "Last session: " + " | ".join(p for p in parts if p)
    return truncate_to_tokens(line, HANDOFF_CAP)[0]


def build_lines(project) -> list[str]:
    ok = lambda n: n.status in L0_STATUSES
    proj = next((n for n in project.list_nodes(types=["Project"]) if ok(n)), None)
    goal = (proj.extra.get("goal") or proj.summary) if proj else "(not set)"
    lines = [f"Goal: {goal}"]

    task = current_task(project)
    if task:
        nxt = f" -> next: {task.extra['next_step']}" if task.extra.get("next_step") else ""
        lines.append(f"Task: {task.title} [{task.extra.get('state', 'todo')}]{nxt}")

    # 600 tokens hold at most a few hundred lines, so reading more than this is wasted work
    for c in project.list_nodes(types=["Constraint"], statuses=L0_STATUSES, limit=MAX_LINES):
        lines.append(f"Constraint: {c.extra.get('rule') or c.title}")

    touches = project.graph.touches_map()
    failures = project.list_nodes(types=["Failure"], statuses=L0_STATUSES)
    failures.sort(key=lambda f: -_failure_rank(touches, task, f))
    for f in failures[:MAX_FAILURES]:
        symptom = f.extra.get("symptom")
        lines.append(f"Avoid: {f.title} - {symptom}" if symptom else f"Avoid: {f.title}")

    sessions = [s for s in project.list_nodes(types=["Session"]) if ok(s)]
    if sessions:
        lines.append(_handoff_line(max(sessions, key=lambda s: (s.created_at, s.id))))
    return lines


def build_l0(project, cap: int) -> tuple[str, list[str], int]:
    return fit(project.name, build_lines(project), cap)


def write_brief(project) -> str:
    """Regenerate BRIEF.md in the store and, when the folder is known, in <folder>/.brain/."""
    cap = project.meta["caps"]["l0"]
    _, kept, _ = build_l0(project, cap)
    text = "\n".join(kept) + "\n"
    atomic_write(project.dir / "BRIEF.md", text)
    if project.folder and (project.folder / ".brain").is_dir():
        atomic_write(project.folder / ".brain" / "BRIEF.md", text)
    return text
