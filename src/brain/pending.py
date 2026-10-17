"""Pending queue for `confirm` capture mode. Approval is human-only: nothing here is reachable from MCP tools."""
import json
from pathlib import Path

from brain.errors import UserError
from brain.fsutil import atomic_write
from brain.models import Edge, Node, now_iso


def _dir(project) -> Path:
    return project.dir / "pending"


def queue(project, node: Node, edges: list[Edge], supersedes: str | None = None, update: bool = False) -> None:
    payload = {"node": node.to_dict(), "supersedes": supersedes, "update": update, "queued_at": now_iso(),
               "edges": [{"type": e.type, "dst": e.dst, "weight": e.weight} for e in edges]}
    atomic_write(_dir(project) / f"{node.id}.json", json.dumps(payload, indent=2, ensure_ascii=False))


def ids(project) -> list[str]:
    return sorted(p.stem for p in _dir(project).glob("*.json"))


def load(project, item_id: str) -> tuple[Node, list[Edge], str | None, bool]:
    path = _dir(project) / f"{item_id}.json"
    if not path.is_file():
        raise UserError(f"no pending item {item_id}")
    data = json.loads(path.read_text(encoding="utf-8"))
    node = Node.from_dict(data["node"])
    edges = [Edge(node.id, e["dst"], e["type"], e.get("weight", 1.0)) for e in data["edges"]]
    return node, edges, data.get("supersedes"), bool(data.get("update"))


def approve(project, item_id: str) -> Node:
    node, edges, supersedes, update = load(project, item_id)
    if node.status == "inferred":  # a human vouching for a guess is what makes it confirmed (same as onboarding)
        node.status = "confirmed"
    if update:
        project.update_node(node)
    elif supersedes:
        project.supersede(supersedes, node, edges)
    else:
        project.add_node(node, edges)
    (_dir(project) / f"{item_id}.json").unlink()
    return node


def edit(project, item_id: str, title: str | None = None, summary: str | None = None) -> Node:
    node, edges, supersedes, update = load(project, item_id)
    if title:
        node.title = title
    if summary:
        node.summary = summary
    from brain.redact import redact_node

    redact_node(node)
    node.validate()
    queue(project, node, edges, supersedes, update)
    return node


def reject(project, item_id: str) -> None:
    load(project, item_id)  # raises if unknown
    (_dir(project) / f"{item_id}.json").unlink()
