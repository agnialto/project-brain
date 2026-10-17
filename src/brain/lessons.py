"""Personal lessons space (PRD section 2): ~/.brain/personal/, optional and off until you use it.

Nothing enters automatically. `brain promote <node-id>` copies one node here with its project pointers stripped, and
nothing leaves unless `brain promote --pull <id>` is run in a project, which queues it for human review. No MCP tool
reads this space, and no search or briefing includes it.
"""
from pathlib import Path

from brain import mirror, pending
from brain.errors import StateError, UserError, ValidationError
from brain.models import ID_RE, Node, new_id
from brain.paths import brain_home, secure_dir
from brain.redact import redact_node


def personal_dir() -> Path:
    return brain_home() / "personal"


def _notes() -> Path:
    return personal_dir() / "notes"


def _check_id(item_id: str) -> str:
    if not ID_RE.match(item_id or ""):
        raise UserError(f"{item_id!r} is not a node id")
    return item_id


def promote(project, node_id: str) -> tuple[Path, bool]:
    """Copy one node. Returns (path, already_there). The copy keeps the lesson, not where it came from."""
    node = project.get_node(_check_id(node_id))
    if node is None:
        raise UserError(f"no node {node_id} in this project")
    lesson = Node.from_dict({**node.to_dict(), "source_refs": [], "cluster_id": None, "superseded_by": None,
                             "valid_until": None, "access_count": 0, "last_accessed": None})
    existing = _notes() / lesson.type.lower() / f"{lesson.id}.md"
    if existing.is_file():
        return existing, True
    secure_dir(personal_dir())
    redact_node(lesson)
    return mirror.write_node(_notes(), lesson.validate(), []), False


def list_lessons() -> list[dict]:
    out = []
    for path in mirror.iter_notes(_notes()):
        try:
            n = mirror.read_node(path)[0]
        except ValidationError:
            continue
        out.append({"id": n.id, "type": n.type, "title": n.title, "summary": n.summary})
    return out


def pull(project, lesson_id: str) -> Node:
    """Queue one lesson in this project for approval. Always queued, whatever the capture mode."""
    if project.state != "active":
        raise StateError(f"project is {project.state}; writes are rejected")
    for path in mirror.iter_notes(_notes()):
        if path.stem == _check_id(lesson_id):
            lesson = mirror.read_node(path)[0]
            copy = Node.from_dict({**lesson.to_dict(), "id": new_id(lesson.type), "status": "inferred",
                                   "source_refs": [], "source_tool": "cli", "cluster_id": None})
            redact_node(copy)
            pending.queue(project, copy.validate(), [])
            return copy
    raise UserError(f"no personal lesson {lesson_id}")
