"""The eleven MCP tools as plain functions. Each takes a Project (or None) and returns compact JSON text.

No tool can create, delete, forget or approve anything, list other projects, or return file contents (R2, R3, R7).
"""
import json
from datetime import datetime, timezone

from brain import brief as briefmod
from brain import activity, pending, search as searchmod, summary
from brain.envelope import UNTRACKED, fit, render
from brain.errors import BrainError, RuleRefused, ValidationError
from brain.models import NODE_TYPES, Edge, Node, new_id, now_iso
from brain.search import covers, norm_path
from brain.tokens import count_tokens

CHECK_LIMIT = 5
CHECK_THRESHOLD = 0.30  # minimum semantic similarity for a plan-text match in check_before
SHOWN_STATUS_LABEL = "[inferred] "
WRITE_TOOLS = ("record_decision", "record_failure", "update_task", "end_session")


def _label(n: Node) -> str:
    return f"{SHOWN_STATUS_LABEL}{n.title}" if n.status == "inferred" else n.title


def _short(n: Node) -> dict:
    return {"id": n.id, "type": n.type, "title": _label(n), "summary": n.summary}


def _clip(text: str, limit: int) -> str:
    text = " ".join(str(text).split())
    return text if len(text) <= limit else text[: limit - 1].rstrip() + "…"


def _err(message: str) -> str:
    return json.dumps({"error": message}, separators=(",", ":"))


def _touch(project, ids: list[str]) -> None:
    """Log what was handed to the agent so the worker can fold it into last_accessed / access_count.
    Reading is allowed while paused, but recording is off, so nothing is logged then."""
    if not ids or project.state != "active":
        return
    stamp = now_iso()
    with open(project.dir / "access.log", "a", encoding="utf-8", newline="\n") as f:
        f.writelines(f"{i}\t{stamp}\n" for i in ids)


def _answer(project, items: list, cap: int, more_via: str | None = None) -> str:
    text, kept, _ = fit(project.name, items, cap, more_via=more_via)
    _touch(project, [i["id"] for i in kept if isinstance(i, dict) and "id" in i])
    return text


def _guard(fn):
    """Turn BrainError into a one-line tool answer instead of a protocol error."""
    def wrapper(project, *args, **kwargs):
        if project is None:
            return UNTRACKED
        try:
            answer = fn(project, *args, **kwargs)
            if fn.__name__ in WRITE_TOOLS:
                data = json.loads(answer)
                if data.get("ok"):
                    activity.log(project, "write", tool=fn.__name__, id=data.get("id"), queued=data.get("queued"))
            return answer
        except RuleRefused as e:
            if fn.__name__ in WRITE_TOOLS:
                activity.log(project, "write_rejected", tool=fn.__name__, state=project.state)
            return json.dumps({"tracked": True, "rejected": str(e)}, separators=(",", ":"))
        except BrainError as e:
            return _err(str(e))
    wrapper.__name__ = fn.__name__
    return wrapper


# ---- read tools ------------------------------------------------------------------------------------
@_guard
def get_briefing(project) -> str:
    return briefmod.build_l0(project, project.meta["caps"]["l0"])[0]


@_guard
def status(project) -> str:
    c = project.counts()
    extra = {"state": project.state, "mode": project.mode, "nodes": c["nodes"], "edges": c["edges"],
             "pending": summary.review_count(project)}
    return render(project.name, [], 0, None, extra)


def _clusters(project) -> list[dict]:
    path = project.dir / "clusters.json"  # written by the background worker (P5)
    if not path.is_file():
        return []
    try:
        cards = json.loads(path.read_text(encoding="utf-8"))
    except json.JSONDecodeError:
        return []
    cards.sort(key=lambda c: -c.get("size", 0))
    return [{"id": c["id"], "title": " ".join(c["title"].split()[:12]), "line": _clip(c.get("line", ""), 240)}
            for c in cards]


@_guard
def list_clusters(project) -> str:
    return fit(project.name, _clusters(project), project.meta["caps"]["l1"], more_via="search")[0]


@_guard
def get_cluster(project, cluster_id: str) -> str:
    nodes = [n for n in project.list_nodes() if n.cluster_id == cluster_id]
    nodes.sort(key=lambda n: (-n.importance, n.id))
    return _answer(project, [_short(n) for n in nodes], project.meta["caps"]["l2"], more_via="search")


def _links(project, node: Node, limit: int = 3) -> list[list[str]]:
    out = []
    # hub nodes can have thousands of edges; read only as many as could be shown
    for e in project.graph.edges_from(node.id, limit * 2):
        other = project.graph.get_node(e.dst)
        if other and other.is_current:
            out.append([e.type, other.id, _clip(other.title, 60)])
    for e in project.graph.edges_to(node.id, limit * 2):
        other = project.graph.get_node(e.src)
        if other and other.is_current:
            out.append([f"<{e.type}", other.id, _clip(other.title, 60)])
    return out[:limit]


@_guard
def search(project, query: str, kinds: list[str] | None = None, k: int = 5, include_history: bool = False,
           touched: list[str] | None = None) -> str:
    wanted = None
    if kinds:
        lookup = {t.lower(): t for t in NODE_TYPES}
        wanted = [lookup.get(str(x).lower()) for x in kinds]
        if None in wanted:
            return _err(f"kinds must be among {list(NODE_TYPES)}")
    k = max(1, min(int(k), 10))
    hits = searchmod.search(project, query, k, wanted, include_history, touched)
    items = []
    for node, _score in hits:
        item = _short(node)
        if include_history and not node.is_current:
            item["until"] = node.valid_until
        links = _links(project, node)
        if links:
            item["links"] = links
        items.append(item)
    return _answer(project, items, project.meta["caps"]["l2"], more_via="search")


@_guard
def get_node(project, id: str, expand: bool = False) -> str:
    node = project.get_node(id)
    if node is None:
        return render(project.name, [], 0, None, {"error": "not_found"})
    item = {**_short(node), "status": node.status, "from": node.valid_from}
    if node.valid_until:
        item["until"], item["superseded_by"] = node.valid_until, node.superseded_by
    if node.body:
        item["body"] = node.body
    item.update({k: v for k, v in node.extra.items() if v not in ("", [], None)})
    if expand:
        item["refs"] = [r["path"] + (f"@{r['commit']}" if r.get("commit") else "") + (f":{r['lines']}" if r.get("lines") else "")
                        for r in node.source_refs]
        item["links"] = _links(project, node, 8)
    return _answer(project, [item], project.meta["caps"]["l3"])


def _ancestors(path: str) -> list[str]:
    """The file itself and each parent folder: a source ref that is a folder covers files below it."""
    parts = norm_path(path).split("/")
    return ["/".join(parts[:i]) for i in range(len(parts), 0, -1)]


def _file_linked(project, files: list[str]) -> dict[str, str]:
    """Node ids linked to these files, found with set queries, not one query per candidate."""
    linked: dict[str, str] = {}
    paths = sorted({a for f in files for a in _ancestors(f)})
    for node_id in project.graph.ids_by_ref_path(paths):
        linked[node_id] = "file"
    covering = [c.id for c in project.list_nodes(types=["Component"])
                if any(covers(c.extra.get("paths", []), f) for f in files)]
    for node_id in project.graph.ids_touching(covering):
        linked.setdefault(node_id, "component")
    return linked


@_guard
def check_before(project, plan: str, files: list[str] | None = None, use_plan: bool = True) -> str:
    """`use_plan=False` links by file and component only: precise and cheap, which is what the edit hook wants."""
    files = (files or [])[:50]
    cap = project.meta["caps"]["check_before"]
    sev = briefmod.SEVERITY
    found: dict[str, tuple[Node, str, float]] = {}
    for node_id, why in (_file_linked(project, files) if files else {}).items():
        n = project.graph.get_node(node_id)
        if n and n.type in ("Failure", "Constraint") and n.is_current:
            found[n.id] = (n, why, 2.0 + sev.get(n.extra.get("severity", "medium"), 2) / 4)
    threshold = project.meta.get("check_threshold", CHECK_THRESHOLD)
    qvec = project.try_embed_query(plan) if use_plan else None
    for node_id, score in (project.vectors.search(qvec, 30) if qvec is not None else []):
        if node_id not in found and score >= threshold:
            node = project.graph.get_node(node_id)
            if node and node.type in ("Failure", "Constraint") and node.is_current:
                found[node_id] = (node, "plan", score)
    ranked = sorted(found.values(), key=lambda t: (-t[2], t[0].id))[:CHECK_LIMIT]
    if not ranked:
        return render(project.name, [], 0, None, {"no_known_issues": True})
    items = []
    for n, why, _ in ranked:
        item = {**_short(n), "why": why}
        if n.extra.get("fix"):
            item["fix"] = _clip(n.extra["fix"], 100)
        items.append(item)
    return _answer(project, items, cap, more_via="search")


# ---- write tools -------------------------------------------------------------------------------------
def _new_node(project, type_: str, title: str, summary: str, extra: dict, files: list[str] | None, source: str,
              body: str = "") -> Node:
    node_id = new_id(type_)
    while project.get_node(node_id) or (project.dir / "pending" / f"{node_id}.json").exists():  # vanishingly rare
        node_id = new_id(type_)
    return Node(id=node_id, type=type_, title=title, summary=_clip(summary, 300), status="confirmed",
                body=body, source_tool=source, source_refs=[{"path": norm_path(f)} for f in (files or [])],
                extra={k: v for k, v in extra.items() if v not in (None, "", [])})


def _resolve_components(project, names: list[str] | None) -> tuple[list[Edge], list[str]]:
    """Link by exact id or title. Unknown names are reported, never created or guessed (R6)."""
    comps = project.list_nodes(types=["Component"])
    lookup = {**{c.id: c for c in comps}, **{c.title.lower(): c for c in comps}}
    edges, unlinked = [], []
    for name in names or []:
        comp = lookup.get(name) or lookup.get(str(name).lower())
        if comp:
            edges.append(Edge("", comp.id, "TOUCHES"))
        else:
            unlinked.append(name)
    return edges, unlinked


def _commit(project, node: Node, edges: list[Edge], supersedes: str | None = None, update: bool = False,
            unlinked: list[str] | None = None) -> str:
    """Queue in confirm mode, write directly in auto mode. Redaction and validation happen first either way."""
    from brain.redact import redact_node

    if project.state != "active":  # R9: reject before touching anything
        raise RuleRefused(f"project is {project.state}; writes are rejected")
    redact_node(node)
    node.validate()
    for e in edges:
        e.src = node.id
        e.validate()
    if supersedes:
        old = project.get_node(supersedes)
        if old is None or not old.is_current:
            raise ValidationError(f"supersedes: {supersedes} is not a current node")
    queued = project.mode == "confirm"
    if queued:
        pending.queue(project, node, edges, supersedes, update)
    elif update:
        project.update_node(node)
    elif supersedes:
        project.supersede(supersedes, node, edges)
    else:
        project.add_node(node, edges)
    result = {"tracked": True, "ok": True, "id": node.id, "queued": queued}
    if unlinked:
        result["unlinked_components"] = unlinked
    if not queued:
        briefmod.write_brief(project)
    return json.dumps(result, separators=(",", ":"))


def _need(**fields):
    missing = [k for k, v in fields.items() if not (v if not isinstance(v, str) else v.strip())]
    if missing:
        raise ValidationError(f"missing: {', '.join(missing)}")


@_guard
def record_decision(project, title: str, choice: str, reason: str, alternatives: list[str] | None = None,
                    files: list[str] | None = None, components: list[str] | None = None,
                    supersedes: str | None = None, kind: str = "decision", source: str = "claude-code") -> str:
    _need(title=title, choice=choice, reason=reason)
    if kind not in ("decision", "constraint"):
        raise ValidationError("kind must be decision or constraint")
    edges, unlinked = _resolve_components(project, components)
    if kind == "constraint":
        node = _new_node(project, "Constraint", title, f"{choice}. {reason}",
                         {"rule": choice, "scope": ", ".join(components or []) or "project"}, files, source, reason)
    else:
        node = _new_node(project, "Decision", title, f"{choice} - {reason}",
                         {"choice": choice, "alternatives": alternatives, "reason": reason}, files, source, reason)
    return _commit(project, node, edges, supersedes, unlinked=unlinked)


@_guard
def record_failure(project, title: str, tried: str, symptom: str, root_cause: str | None = None,
                   fix: str | None = None, files: list[str] | None = None, components: list[str] | None = None,
                   severity: str = "medium", source: str = "claude-code") -> str:
    _need(title=title, tried=tried, symptom=symptom)
    edges, unlinked = _resolve_components(project, components)
    node = _new_node(project, "Failure", title, f"{symptom} (tried: {tried})",
                     {"tried": tried, "symptom": symptom, "root_cause": root_cause, "fix": fix, "severity": severity},
                     files, source)
    return _commit(project, node, edges, unlinked=unlinked)


@_guard
def update_task(project, title: str, state: str, next_step: str | None = None, source: str = "claude-code") -> str:
    _need(title=title, state=state)
    existing = next((t for t in project.list_nodes(types=["Task"]) if t.title.lower() == title.strip().lower()), None)
    summary = f"{title} [{state}]" + (f" next: {next_step}" if next_step else "")
    extra = {"state": state, "next_step": next_step}
    if existing:
        existing.summary = _clip(summary, 300)
        existing.extra = {k: v for k, v in extra.items() if v not in (None, "", [])}
        return _commit(project, existing, project.graph.edges_from(existing.id), update=True)
    return _commit(project, _new_node(project, "Task", title, summary, extra, None, source), [])


@_guard
def end_session(project, done: list[str], in_progress: list[str], next_step: str, gotchas: list[str] | None = None,
                source: str = "claude-code", title: str | None = None) -> str:
    _need(next_step=next_step)
    day = datetime.now(timezone.utc).strftime("%Y-%m-%d")
    summary = f"Done: {'; '.join(done) or 'nothing recorded'}. Next: {next_step}"
    body = "\n".join([*(f"done: {x}" for x in done), *(f"in progress: {x}" for x in in_progress),
                      f"next: {next_step}", *(f"gotcha: {x}" for x in gotchas or [])])
    node = _new_node(project, "Session", title or f"Handoff {day}", summary,
                     {"done": done, "in_progress": in_progress, "next_step": next_step, "gotchas": gotchas},
                     None, source, body)
    return _commit(project, node, [])
