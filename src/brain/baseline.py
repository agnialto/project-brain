"""Baseline: the point `brain refresh` compares against. A git commit when there is one, else a tree hash."""
import hashlib
import json
from pathlib import Path

from brain.fsutil import atomic_write
from brain.scan import FileInfo, _git, list_files

MANIFEST = "baseline_manifest.json"


def manifest_of(files: list[FileInfo]) -> dict[str, list[int]]:
    return {f.path: [f.size, f.mtime_ns] for f in files}


def git_head(folder: Path) -> str | None:
    out = _git(folder, "rev-parse", "HEAD")
    return out.strip() if out and out.strip() else None


def tree_hash(manifest: dict) -> str:
    h = hashlib.sha256()
    for path in sorted(manifest):
        h.update(f"{path}\0{manifest[path][0]}\0{manifest[path][1]}\n".encode())
    return h.hexdigest()


def take(folder: Path, files: list[FileInfo] | None = None) -> tuple[str, dict]:
    files = list_files(folder)[0] if files is None else files
    manifest = manifest_of(files)
    return git_head(folder) or tree_hash(manifest), manifest


def save(project, baseline_id: str, manifest: dict) -> None:
    atomic_write(project.dir / MANIFEST, json.dumps(manifest, separators=(",", ":")))
    project._save_meta(baseline=baseline_id)


def load(project) -> dict:
    path = project.dir / MANIFEST
    return json.loads(path.read_text(encoding="utf-8")) if path.is_file() else {}
