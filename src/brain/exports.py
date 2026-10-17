"""`brain export`: a portable copy of exactly one project (PRD sections 9 and 12).

What leaves is what is stored: typed notes with pointers, never file contents or chat text, and nothing that names
this machine's folders. Other projects and the personal lessons space are never included (R3).
"""
import json
import shutil
from pathlib import Path

from brain import refresh
from brain.errors import UserError
from brain.fsutil import atomic_write
from brain.models import now_iso

JSON_FORMAT = "brain-export"
MD_FORMAT = "brain-export-md"


def _header(project, fmt: str) -> dict:
    return {"format": fmt, "version": 1, "exported_at": now_iso(),
            "project": {"name": project.name, "state": project.state, "capture_mode": project.mode},
            "counts": project.counts()}


def export_json(project) -> dict:
    clusters = []
    try:
        clusters = json.loads((project.dir / "clusters.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        pass
    return {**_header(project, JSON_FORMAT),
            "nodes": [n.to_dict() for n in project.list_nodes(include_history=True)],
            "edges": [{"src": e.src, "dst": e.dst, "type": e.type, "weight": e.weight} for e in project.graph.all_edges()],
            "clusters": clusters, "stale": refresh._load_stale(project)}


def _is_previous_export(path: Path) -> bool:
    try:
        return json.loads((path / "project.json").read_text(encoding="utf-8")).get("format") == MD_FORMAT
    except (OSError, ValueError):
        return False


def write_json(project, out: Path, force: bool) -> Path:
    if out.exists() and not force:
        raise UserError(f"{out} already exists; pass --force to replace it")
    atomic_write(out, json.dumps(export_json(project), indent=2, ensure_ascii=False))
    return out


def write_md(project, out: Path, force: bool) -> Path:
    """The markdown mirror as it is on disk, plus BRIEF.md and a small project.json."""
    if out.exists():
        if not force:
            raise UserError(f"{out} already exists; pass --force to replace it")
        if not _is_previous_export(out):  # never delete a folder that is not one of our exports
            raise UserError(f"{out} is not a previous Brain export, so it will not be replaced")
        shutil.rmtree(out)
    shutil.copytree(project.dir / "notes", out / "notes")
    if (project.dir / "BRIEF.md").is_file():
        shutil.copy2(project.dir / "BRIEF.md", out / "BRIEF.md")
    atomic_write(out / "project.json", json.dumps(_header(project, MD_FORMAT), indent=2))
    return out
