"""Read-only health checks. The worker runs them to act, `brain doctor` runs them to report (PRD section 11).

Nothing here writes to the store. Each finding names the node and suggests one action.
"""
import json

from brain import baseline, brief, mirror, refresh
from brain.errors import ValidationError
from brain.scan import list_files
from brain.tokens import count_tokens
from brain.vectors import HashEmbedder

CONTRADICTION_SIMILARITY = 0.45   # two decisions this alike are answering the same question
MAX_DECISIONS_PER_COMPONENT = 200
CARD_CAP_TOKENS = 100
NO_ORPHAN_CHECK = ("Project", "Session")  # these are naturally unlinked


def _short(node) -> dict:
    return {"id": node.id, "type": node.type, "title": node.title}


def stale(project) -> list[dict]:
    """Flags saved by earlier runs plus anything stale right now, without saving."""
    saved = refresh._load_stale(project)
    live = {}
    if project.folder is not None:
        files, _ = list_files(project.folder)
        live = refresh.find_new_stale(project, baseline.load(project), baseline.manifest_of(files))
    out = []
    for node_id, info in {**saved, **live}.items():
        node = project.get_node(node_id)
        if node is not None and node.is_current:
            out.append({**_short(node), **info,
                        "action": "Re-read the source and update the note, or reject it if it no longer applies"})
    return sorted(out, key=lambda x: x["id"])


def contradictions(project) -> list[dict]:
    """Two current Decisions on the same component with different choices and near-identical subject matter."""
    embedder = HashEmbedder()  # a stable, offline text measure, whatever embedder the index uses
    by_comp: dict[str, list] = {}
    components = {c.id for c in project.list_nodes(types=["Component"])}
    touches = project.graph.touches_map()
    for d in project.list_nodes(types=["Decision"]):
        for comp in touches.get(d.id, set()) & components:
            by_comp.setdefault(comp, []).append(d)
    out = []
    for comp, decisions in sorted(by_comp.items()):
        decisions = sorted(decisions, key=lambda d: d.created_at)[-MAX_DECISIONS_PER_COMPONENT:]
        vecs = {d.id: embedder.embed(f"{d.title}. {d.summary}") for d in decisions}
        for i, a in enumerate(decisions):
            for b in decisions[i + 1:]:
                ca, cb = (a.extra.get("choice") or "").strip().lower(), (b.extra.get("choice") or "").strip().lower()
                if not ca or not cb or ca == cb:
                    continue
                sim = sum(x * y for x, y in zip(vecs[a.id], vecs[b.id]))
                if sim >= CONTRADICTION_SIMILARITY:
                    first, second = sorted((a, b), key=lambda n: n.id)
                    out.append({"a": first.id, "b": second.id, "component": comp, "a_title": first.title,
                                "b_title": second.title, "a_choice": first.extra.get("choice"),
                                "b_choice": second.extra.get("choice"),
                                "action": "Decide which stands and supersede the other (record_decision with supersedes)"})
    return out


def orphans(project) -> list[dict]:
    linked = set()
    for e in project.graph.all_edges():
        linked.add(e.src)
        linked.add(e.dst)
    def global_rule(n) -> bool:  # a project-wide rule has nothing to link to by definition
        return n.type == "Constraint" and n.extra.get("scope", "project") == "project"

    return [{**_short(n), "action": "Link it to a component or reject it"}
            for n in project.list_nodes()
            if n.id not in linked and n.type not in NO_ORPHAN_CHECK and not global_rule(n)]


def cap_violations(project) -> list[dict]:
    out = []
    cards = project.dir / "clusters.json"
    if cards.is_file():
        try:
            for c in json.loads(cards.read_text(encoding="utf-8")):
                tokens = count_tokens(json.dumps(c))
                if tokens > CARD_CAP_TOKENS:
                    out.append({"kind": "cluster_card", "id": c.get("id"), "tokens": tokens, "cap": CARD_CAP_TOKENS,
                                "action": "Run brain maintain to regenerate the card"})
        except json.JSONDecodeError:
            out.append({"kind": "cluster_card", "id": None, "action": "Run brain maintain to rebuild clusters.json"})
    cap = project.meta["caps"]["l0"]
    brief_file = project.dir / "BRIEF.md"
    if brief_file.is_file() and count_tokens(brief_file.read_text(encoding="utf-8")) > cap:
        out.append({"kind": "brief", "id": None, "cap": cap, "action": "Run brain maintain to regenerate BRIEF.md"})
    if project.state == "active":
        _, _, dropped = brief.build_l0(project, cap)
        if dropped:
            out.append({"kind": "brief_overflow", "id": None, "dropped": dropped, "cap": cap,
                        "action": "Supersede or reject low-value constraints and failures so the briefing fits"})
    for path in mirror.iter_notes(project.dir / "notes"):
        try:
            mirror.read_node(path)
        except ValidationError as e:
            out.append({"kind": "note_invalid", "id": path.stem, "detail": str(e),
                        "action": "Fix the markdown file, then run brain rebuild"})
    return out


def merge_proposals(project) -> list[dict]:
    """Open proposals whose two notes are both still current (one query, however many proposals there are)."""
    path = project.dir / "proposals.json"
    if not path.is_file():
        return []
    current = project.graph.current_ids()
    return [p for p in json.loads(path.read_text(encoding="utf-8"))
            if p["status"] == "open" and p["keep"] in current and p["drop"] in current]


def report(project) -> dict:
    return {"project": project.name, "state": project.state, "stale": stale(project),
            "contradictions": contradictions(project), "orphans": orphans(project),
            "cap_violations": cap_violations(project), "merge_proposals": merge_proposals(project)}
