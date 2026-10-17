"""Onboarding staging area (R9): the draft graph waits here, outside the live graph, until the human approves it.

Layout: <project>/staging/nodes/<id>.json, each {"node", "edges", "decision"}; decision is null or "approved".
Rejected items are deleted, not stored.
"""
import json
import shutil
from dataclasses import dataclass
from pathlib import Path

from brain import activity, baseline
from brain.errors import StateError, UserError, ValidationError
from brain.fsutil import atomic_write
from brain.models import Edge, Node
from brain.redact import redact_node

STAGEABLE = ("scanned", "inferred")
_ORDER = {"Project": 0, "Component": 1, "Constraint": 2, "Decision": 3, "Failure": 4, "Task": 5, "Session": 6}


@dataclass
class Item:
    node: Node
    edges: list
    decision: str | None


def _dir(project) -> Path:
    return project.dir / "staging" / "nodes"


def _require_onboarding(project) -> None:
    if project.state != "onboarding":
        raise StateError(f"staging is only open during onboarding (state is {project.state}); use the MCP tools")


def _save(project, node: Node, edges: list[Edge], decision: str | None) -> None:
    payload = {"node": node.to_dict(), "decision": decision,
               "edges": [{"type": e.type, "dst": e.dst, "weight": e.weight} for e in edges]}
    atomic_write(_dir(project) / f"{node.id}.json", json.dumps(payload, indent=2, ensure_ascii=False))


def _load(path: Path) -> Item:
    data = json.loads(path.read_text(encoding="utf-8"))
    node = Node.from_dict(data["node"])
    return Item(node, [Edge(node.id, e["dst"], e["type"], e.get("weight", 1.0)) for e in data["edges"]], data.get("decision"))


def items(project) -> list[Item]:
    found = [_load(p) for p in sorted(_dir(project).glob("*.json"))]
    found.sort(key=lambda i: (_ORDER.get(i.node.type, 9), i.node.created_at, i.node.id))
    return found


def get(project, item_id: str) -> Item:
    path = _dir(project) / f"{item_id}.json"
    if not path.is_file():
        raise UserError(f"no staged item {item_id}")
    return _load(path)


def stage_many(project, batch: list[tuple[Node, list[Edge]]], allow_confirmed: bool = False) -> int:
    """Validate and stage a batch. Edges may point at other nodes in the batch or already staged."""
    _require_onboarding(project)
    if len({n.id for n, _ in batch}) != len(batch):
        raise ValidationError("two staged notes share an id")
    known = {i.node.id for i in items(project)} | {n.id for n, _ in batch}
    for node, edges in batch:
        if node.status not in STAGEABLE and not (allow_confirmed and node.status == "confirmed"):
            raise ValidationError(f"{node.id}: staged notes are scanned or inferred; only a human confirms")
        redact_node(node)
        node.validate()
        for e in edges:
            e.src = node.id
            e.validate()
            if e.dst not in known:
                raise ValidationError(f"{node.id}: edge target {e.dst} is not staged")
    for node, edges in batch:
        _save(project, node, edges, None)
    return len(batch)


def stage_specs(project, specs: list[dict], source_tool: str = "cli") -> list[str]:
    """Stage agent-proposed notes from JSON specs: {type,title,summary,status?,body?,extra?,files?,touches?}."""
    from brain.models import new_id

    staged_components = {i.node.title.lower(): i.node.id for i in items(project) if i.node.type == "Component"}
    batch = []
    for s in specs:
        if not isinstance(s, dict) or not s.get("type") or not s.get("title") or not s.get("summary"):
            raise ValidationError("each note needs type, title and summary")
        node = Node(id=new_id(s["type"]), type=s["type"], title=s["title"], summary=s["summary"],
                    status=s.get("status", "inferred"), body=s.get("body", ""), source_tool=source_tool,
                    source_refs=[{"path": f} for f in s.get("files", [])], extra=dict(s.get("extra", {})))
        edges = []
        for name in s.get("touches", []):
            target = staged_components.get(str(name).lower())
            if target is None:
                raise ValidationError(f"touches: no staged component named {name!r}")
            edges.append(Edge("", target, "TOUCHES"))
        batch.append((node, edges))
    stage_many(project, batch)
    return [n.id for n, _ in batch]


def replace(project, node: Node, edges: list[Edge], allow_confirmed: bool = True) -> None:
    """Overwrite a staged node in place (used by the interview and by human edits)."""
    _require_onboarding(project)
    if node.status == "confirmed" and not allow_confirmed:
        raise ValidationError("only a human confirms")
    redact_node(node)
    node.validate()
    old = get(project, node.id)
    _save(project, node, edges, old.decision)


def delete(project, item_id: str) -> None:
    (_dir(project) / f"{item_id}.json").unlink(missing_ok=True)


def approve(project, item_id: str) -> Node:
    """Human approval. A reconstructed guess becomes confirmed because a human vouched for it."""
    _require_onboarding(project)
    item = get(project, item_id)
    if item.node.status == "inferred":
        item.node.status = "confirmed"
    _save(project, item.node, item.edges, "approved")
    return item.node


def reject(project, item_id: str) -> None:
    _require_onboarding(project)
    get(project, item_id)
    delete(project, item_id)


def edit(project, item_id: str, title: str | None = None, summary: str | None = None) -> Node:
    _require_onboarding(project)
    item = get(project, item_id)
    if title:
        item.node.title = title
    if summary:
        item.node.summary = summary
    redact_node(item.node)
    item.node.validate()
    _save(project, item.node, item.edges, item.decision)
    return item.node


def undecided(project) -> list[Item]:
    return [i for i in items(project) if i.decision != "approved"]


def commit(project) -> dict:
    """Move approved nodes into the live graph, build the index, write BRIEF.md, record the baseline, go Active."""
    from brain import brief

    _require_onboarding(project)
    todo = undecided(project)
    if todo:
        raise UserError(f"{len(todo)} staged items still need a decision; run 'brain review'")
    approved = items(project)
    ids = {i.node.id for i in approved}
    batch = [(i.node, [e for e in i.edges if e.dst in ids]) for i in approved]
    if batch:
        project.add_many(batch, force=True)
    folder = project.folder
    if folder is None:
        raise UserError("cannot record a baseline: this project's folder is unknown")
    base_id, manifest = baseline.take(folder)
    baseline.save(project, base_id, manifest)
    project.set_state("active")
    activity.log(project, "commit", nodes=len(batch))
    brief.write_brief(project)
    shutil.rmtree(project.dir / "staging", ignore_errors=True)
    return {"committed": len(batch), "baseline": base_id}
