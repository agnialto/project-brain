"""Turn scan facts into typed draft nodes. Facts read from files are `scanned`; guesses from history are `inferred`.
Never `confirmed`: only a human confirms (R6)."""
from brain.models import Edge, Node, new_id
from brain.scan import Scan

MAX_TASKS = 15


def title_of(text: str, words: int = 12) -> str:
    return " ".join(text.split()[:words])


def clip(text: str, limit: int = 300) -> str:
    text = " ".join(str(text).split())
    return text if len(text) <= limit else text[: limit - 1].rstrip() + "…"


def _covering(components: list[tuple[str, str]], path: str) -> str | None:
    """Id of the deepest component whose folder contains this path."""
    best = None
    for comp_path, comp_id in components:
        if path == comp_path or path.startswith(comp_path.rstrip("/") + "/"):
            if best is None or len(comp_path) > len(best[0]):
                best = (comp_path, comp_id)
    return best[1] if best else None


def build_draft(scan: Scan, existing_components: list[tuple[str, str]] | None = None,
                include_project: bool = True, include_history: bool = True) -> list[tuple[Node, list[Edge]]]:
    items: list[tuple[Node, list[Edge]]] = []
    comps: list[tuple[str, str]] = list(existing_components or [])
    project_id = None

    if include_project:
        bits = [f"Languages: {', '.join(f'{k} {v}' for k, v in list(scan.languages.items())[:4])}" if scan.languages else "",
                f"Tests: {scan.tests['path']}/ ({scan.tests['files']} files)" if scan.tests else "",
                f"CI: {', '.join(scan.ci[:3])}" if scan.ci else "",
                f"Entry points: {', '.join(scan.entry_points[:4])}" if scan.entry_points else ""]
        project = Node(
            id=new_id("Project"), type="Project", title=title_of(scan.name) or "Project",
            summary=clip(f"{scan.name}: {scan.goal}" if scan.goal else f"Project {scan.name}"), status="scanned",
            body="\n".join(b for b in bits if b),
            extra={k: v for k, v in (("goal", scan.goal), ("stack", scan.stack)) if v})
        project_id = project.id
        items.append((project, []))

    for c in scan.components:
        node = Node(id=new_id("Component"), type="Component", title=title_of(c["name"].replace("_", " ").replace("-", " ")),
                    summary=clip(f"{c['files']} {c['language']} files in {c['path']}/"), status="scanned",
                    source_refs=[{"path": c["path"]}], extra={"paths": [c["path"]], "kind": "module"})
        edges = [Edge("", project_id, "PART_OF")] if project_id else []
        items.append((node, edges))
        comps.append((c["path"], node.id))

    for t in scan.todos[:MAX_TASKS]:
        node = Node(id=new_id("Task"), type="Task", title=title_of(f"{t['kind']}: {t['text']}"),
                    summary=clip(f"{t['kind']} in {t['path']}:{t['line']} - {t['text']}"), status="scanned",
                    source_refs=[{"path": t["path"], "lines": str(t["line"])}], extra={"state": "todo"})
        owner = _covering(comps, t["path"])
        items.append((node, [Edge("", owner, "TOUCHES")] if owner else []))

    for a in scan.adrs:
        node = Node(id=new_id("Decision"), type="Decision", title=title_of(a["title"]),
                    summary=clip(a["summary"] or a["title"]), status="scanned", source_refs=[{"path": a["path"]}])
        owner = _covering(comps, a["path"])
        items.append((node, [Edge("", owner, "TOUCHES")] if owner else []))

    if include_history:
        for h in scan.history_decisions:
            ref = {"path": h["path"], "commit": h["commit"]}
            node = Node(id=new_id("Decision"), type="Decision", title=title_of(h["subject"]),
                        summary=clip(f"{h['subject']} (git {h['date']}, {h['commit'][:8]})"), status="inferred",
                        source_refs=[ref], extra={"choice": clip(h["subject"], 120)})
            owner = _covering(comps, h["path"])
            items.append((node, [Edge("", owner, "TOUCHES")] if owner else []))
        for h in scan.history_failures:
            ref = {"path": h["path"], "commit": h["commit"]}
            node = Node(id=new_id("Failure"), type="Failure", title=title_of(h["subject"]),
                        summary=clip(f"{h['subject']} (git {h['date']}, {h['commit'][:8]})"), status="inferred",
                        source_refs=[ref], extra={"tried": clip(h["subject"], 120), "severity": "medium"})
            owner = _covering(comps, h["path"])
            items.append((node, [Edge("", owner, "TOUCHES")] if owner else []))
    return items
