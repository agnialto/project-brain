"""`brain refresh`: rescan only what changed since the baseline (PRD section 5).

Adds new `scanned` nodes, flags nodes whose source files were deleted or rewritten as stale (nothing is deleted),
and moves the baseline forward. Idempotent: a second run right after finds nothing new.
"""
import json
from datetime import datetime, timezone

from brain import baseline, brief
from brain.draft import build_draft
from brain.fsutil import atomic_write
from brain.models import now_iso
from brain.scan import list_files, scan_folder

STALE_FILE = "stale.json"


def _load_stale(project) -> dict:
    p = project.dir / STALE_FILE
    return json.loads(p.read_text(encoding="utf-8")) if p.is_file() else {}


def find_new_stale(project, old: dict, now: dict) -> dict:
    """Nodes whose source files were deleted or rewritten since the baseline and are not flagged yet.
    Read-only: callers decide whether to persist the result."""
    if not old:
        return {}  # no baseline manifest, so nothing can be said about change
    already = _load_stale(project)
    changed = {p for p in set(now) & set(old) if now[p] != old[p]}
    found = {}
    for node in project.list_nodes():
        if node.id in already:
            continue
        for ref in node.source_refs:
            path = ref["path"]
            under = [p for p in now if p == path or p.startswith(path.rstrip("/") + "/")]
            was_known = path in old or any(p.startswith(path.rstrip("/") + "/") for p in old)
            reason = None
            if not under and was_known:
                reason = "deleted"  # a file or a whole folder is gone
            elif path in now and path in changed:
                reason = "changed"
            if reason:
                found[node.id] = {"reason": reason, "path": path, "at": now_iso()}
                break
    return found


def refresh(project) -> dict:
    project._require_writable()
    folder = project.folder
    old = baseline.load(project)
    files, _ = list_files(folder)
    now = baseline.manifest_of(files)
    added = sorted(set(now) - set(old))
    removed = sorted(set(old) - set(now))
    changed = sorted(p for p in set(now) & set(old) if now[p] != old[p])

    stale = _load_stale(project)
    new_flags = find_new_stale(project, old, now)
    stale.update(new_flags)
    flagged = len(new_flags)

    new_items = []
    if added or changed:
        scan = scan_folder(folder, only=set(added) | set(changed))
        known_comps = [(c.extra["paths"][0], c.id) for c in project.list_nodes(types=["Component"]) if c.extra.get("paths")]
        have = {(n.type, n.title) for n in project.list_nodes(include_history=True)}
        scan.components = [c for c in scan.components if c["path"] not in {p for p, _ in known_comps}
                           and any(a == c["path"] or a.startswith(c["path"] + "/") for a in added)]
        for node, edges in build_draft(scan, known_comps, include_project=False, include_history=False):
            key = (node.type, node.title)
            if key not in have:
                have.add(key)
                new_items.append((node, edges))
        if new_items:
            project.add_many(new_items)

    if flagged:
        atomic_write(project.dir / STALE_FILE, json.dumps(stale, indent=2))
    base_id, manifest = baseline.take(folder, files)
    baseline.save(project, base_id, manifest)
    brief.write_brief(project)
    return {"added": len(new_items), "stale": flagged, "files_added": len(added), "files_removed": len(removed),
            "files_changed": len(changed), "baseline": base_id}
