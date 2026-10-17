"""Markdown mirror: one file per node, the source of truth (R8).

Layout: a JSON front matter block (every field except body, plus outgoing edges), then the body.
"""
import json
from pathlib import Path

from brain.errors import ValidationError
from brain.fsutil import atomic_write
from brain.models import TYPE_DIR, Edge, Node

_FENCE = "---\n"


def note_path(notes_dir: Path, node: Node) -> Path:
    return notes_dir / TYPE_DIR[node.type] / f"{node.id}.md"


def write_node(notes_dir: Path, node: Node, edges: list[Edge]) -> Path:
    meta = node.to_dict()
    body = meta.pop("body")
    meta["edges"] = [{"type": e.type, "dst": e.dst, "weight": e.weight} for e in edges]
    text = f"{_FENCE}{json.dumps(meta, indent=2, ensure_ascii=False)}\n{_FENCE}\n{body}\n"
    path = note_path(notes_dir, node)
    atomic_write(path, text)
    return path


def read_node(path: Path) -> tuple[Node, list[Edge]]:
    text = path.read_text(encoding="utf-8")
    if not text.startswith(_FENCE) or ("\n" + _FENCE) not in text[len(_FENCE):]:
        raise ValidationError(f"{path.name}: missing front matter")
    head, _, body = text[len(_FENCE):].partition("\n" + _FENCE)
    try:
        meta = json.loads(head)
    except json.JSONDecodeError as e:
        raise ValidationError(f"{path.name}: bad front matter: {e}") from e
    edges = [Edge(src=meta.get("id", ""), dst=e["dst"], type=e["type"], weight=e.get("weight", 1.0))
             for e in meta.pop("edges", [])]
    meta["body"] = body.strip()
    node = Node.from_dict(meta).validate()
    return node, [e.validate() for e in edges]


def iter_notes(notes_dir: Path):
    yield from sorted(Path(notes_dir).glob("*/*.md"))
