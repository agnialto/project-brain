"""Background worker (PRD section 11). Never calls a paid API: a local Ollama when one is running, plain
heuristics otherwise.

Jobs run in this order: fold access, embed, stale check, decay, archive, deduplicate, contradiction check,
recluster, regenerate BRIEF.md. Every job is idempotent and safe to interrupt: state is saved last, writes
are atomic, and nothing current is deleted. Only active projects are maintained.
"""
import hashlib
import json
import os
import time
from collections import defaultdict
from datetime import datetime, timedelta, timezone

import numpy as np

from brain import baseline, brief, checks, cluster, ollama, refresh
from brain.draft import clip
from brain.errors import EmbedderUnavailable, UserError
from brain.fsutil import atomic_write
from brain.models import Edge, Node, new_id
from brain.scan import list_files

DEFAULTS = {"dedupe_threshold": 0.92, "decay_per_week": 0.02, "archive_below": 0.2, "archive_min_age_days": 30,
            "archive_min_group": 3, "idle_minutes": 30}
ARCHIVABLE = ("Task", "Decision", "Failure", "Session")  # constraints, components and the project note stay put
LOG_ROTATE_BYTES = 5 * 1024 * 1024
LOCK_STALE_SECONDS = 600
DEDUPE_CHUNK = 500
STATE_FILE = "worker_state.json"


def _iso(dt: datetime) -> str:
    return dt.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _parse(stamp: str) -> datetime:
    return datetime.strptime(stamp, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc)


def setting(project, key: str):
    return project.meta.get(key, DEFAULTS[key])


# ---- bookkeeping -------------------------------------------------------------------------------------------------
class Log:
    """maintenance.log: every change the worker makes, rotated at 5 MB. Contains titles and ids, never file contents."""

    def __init__(self, project, now: datetime):
        self.path = project.dir / "maintenance.log"
        self.stamp = _iso(now)
        self.lines: list[str] = []
        if self.path.is_file() and self.path.stat().st_size > LOG_ROTATE_BYTES:
            os.replace(self.path, self.path.with_name("maintenance.log.1"))

    def line(self, job: str, message: str) -> None:
        self.lines.append(f"{self.stamp} {job} {message}")

    def flush(self) -> None:
        if self.lines:
            with open(self.path, "a", encoding="utf-8", newline="\n") as f:
                f.write("\n".join(self.lines) + "\n")


def _load_json(path, default):
    try:
        return json.loads(path.read_text(encoding="utf-8")) if path.is_file() else default
    except json.JSONDecodeError:
        return default


def _write_if_changed(path, text: str) -> bool:
    if path.is_file() and path.read_text(encoding="utf-8") == text:
        return False
    atomic_write(path, text)
    return True


class Lock:
    """One maintenance run per project at a time, across processes."""

    def __init__(self, project):
        self.path = project.dir / "maintenance.lock"

    def __enter__(self):
        for _ in range(2):
            try:
                os.close(os.open(self.path, os.O_CREAT | os.O_EXCL | os.O_WRONLY))
                return self
            except FileExistsError:
                if time.time() - self.path.stat().st_mtime > LOCK_STALE_SECONDS:
                    self.path.unlink(missing_ok=True)  # left behind by a killed run
                    continue
                return None
        return None

    def __exit__(self, *exc):
        self.path.unlink(missing_ok=True)


class Ctx:
    """The current graph in memory for one run: nodes, edges between current nodes, fingerprints, vectors."""

    def __init__(self, project):
        self.project = project
        self.nodes = project.list_nodes()
        self.by_id = {n.id: n for n in self.nodes}
        self.out: dict[str, list] = defaultdict(list)
        self.inn: dict[str, list] = defaultdict(list)
        for e in project.graph.all_edges():
            if e.src in self.by_id and e.dst in self.by_id:
                self.out[e.src].append((e.type, e.dst))
                self.inn[e.dst].append((e.type, e.src))
        self.fps = {n.id: self._fingerprint(n) for n in self.nodes}
        self._matrix = None

    def _fingerprint(self, n: Node) -> str:
        h = hashlib.sha1(usedforsecurity=False)  # a change fingerprint, not a security hash
        h.update("|".join((n.type, n.title, n.summary, n.status)).encode())
        h.update(repr(sorted(self.out.get(n.id, ()))).encode())
        h.update(repr(sorted(self.inn.get(n.id, ()))).encode())
        return h.hexdigest()[:16]

    def neighbors(self, node_id: str) -> set[str]:
        return {d for _, d in self.out.get(node_id, ())} | {s for _, s in self.inn.get(node_id, ())}

    def matrix(self):
        if self._matrix is None:
            ids, mat = self.project.vectors.all_vectors()
            self._matrix = (ids, mat, {i: n for n, i in enumerate(ids)})
        return self._matrix

    def rows(self, order: list[str]) -> np.ndarray:
        ids, mat, index = self.matrix()
        out = np.zeros((len(order), mat.shape[1]), dtype=np.float32)
        for n, i in enumerate(order):
            if i in index:
                out[n] = mat[index[i]]
        return out

    def dirty(self, st: dict) -> set[str]:
        old = st.get("fp", {})
        return {i for i, fp in self.fps.items() if old.get(i) != fp}


# ---- jobs --------------------------------------------------------------------------------------------------------------
def fold_access(project, log) -> int:
    """Fold the access log the tools wrote into last_accessed / access_count."""
    path = project.dir / "access.log"
    if not path.is_file():
        return 0
    taking = path.with_name("access.log.folding")
    os.replace(path, taking)  # new reads append to a fresh log while this one is folded
    agg: dict[str, list] = {}
    for line in taking.read_text(encoding="utf-8").splitlines():
        parts = line.split("\t")
        if len(parts) == 2:
            entry = agg.setdefault(parts[0], [0, parts[1]])
            entry[0] += 1
            entry[1] = max(entry[1], parts[1])
    nodes = []
    for node_id, (count, last) in agg.items():
        node = project.get_node(node_id)
        if node is not None:
            node.access_count += count
            node.last_accessed = max(node.last_accessed or "", last)
            nodes.append(node)
    project.rewrite_nodes(nodes)
    taking.unlink(missing_ok=True)
    if nodes:
        log.line("access", f"folded {sum(a[0] for a in agg.values())} reads into {len(nodes)} notes")
    return len(nodes)


def _switch_embedder(project, kind: str, dim: int, vectors: list, ids: list, log) -> None:
    project._save_meta(embedder=kind, vector_dim=dim)
    project.vectors.reset(dim)  # emptied in place at the new dimension; nothing is deleted
    project.vectors.upsert_many(list(zip(ids, vectors)))
    log.line("embed", f"switched the vector index to {kind} (dimension {dim}) for {len(ids)} notes")


def embed_job(project, log) -> tuple[str, int]:
    """Use Ollama's embedding model when it is running here, else the bundled hash embedder; fill missing vectors."""
    from brain.vectors import HashEmbedder

    preference = project.meta.get("embedder_preference", "auto")
    current = project.meta.get("embedder", "hash")
    embedded = 0
    nodes = project.graph.list_nodes(include_history=True)
    ids = [n.id for n in nodes]
    texts = [project._embed_text(n) for n in nodes]
    if preference in ("auto", "ollama") and current != "ollama":
        cfg = project.ollama_cfg()
        client = ollama.probe(cfg)
        if client is not None:
            try:
                emb = ollama.OllamaEmbedder(client, cfg["embed_model"], 0)
                vecs = emb.embed_many(texts) if texts else []
                dim = len(vecs[0]) if vecs else len(client.embed(["dimension probe"], cfg["embed_model"])[0])
                _switch_embedder(project, "ollama", dim, vecs, ids, log)
                return "ollama", len(ids)
            except EmbedderUnavailable:
                pass  # stay on the current embedder; try again next run
    elif preference == "hash" and current != "hash":
        emb = HashEmbedder()
        _switch_embedder(project, "hash", emb.dim, emb.embed_many(texts), ids, log)
        return "hash", len(ids)
    missing = set(project.missing_vector_ids())
    if missing:
        pairs = project.embed_nodes([n for n in nodes if n.id in missing])
        project.vectors.upsert_many(pairs)
        embedded = len(pairs)
        if embedded:
            log.line("embed", f"embedded {embedded} notes")
    return project.meta.get("embedder", "hash"), embedded


def stale_job(project, log) -> int:
    if project.folder is None:
        return 0
    files, _ = list_files(project.folder)
    found = refresh.find_new_stale(project, baseline.load(project), baseline.manifest_of(files))
    if found:
        saved = refresh._load_stale(project)
        saved.update(found)
        atomic_write(project.dir / refresh.STALE_FILE, json.dumps(saved, indent=2))
        for node_id, info in found.items():
            log.line("stale", f"{node_id} {info['reason']} {info['path']}")
    return len(found)


def decay_job(project, st: dict, now: datetime, log) -> int:
    """importance falls 2% per whole week unless the note was read since the last decay."""
    through = st.get("decayed_through")
    if not through:
        st["decayed_through"] = _iso(now)
        return 0
    start = _parse(through)
    weeks = int((now - start).total_seconds() // (7 * 86400))
    if weeks <= 0:
        return 0
    factor = (1 - setting(project, "decay_per_week")) ** weeks
    changed = []
    for n in project.list_nodes():
        if n.last_accessed and _parse(n.last_accessed) >= start:
            continue
        lowered = max(0.01, n.importance * factor)
        if lowered != n.importance:
            n.importance = lowered
            changed.append(n)
    project.rewrite_nodes(changed)
    st["decayed_through"] = _iso(start + timedelta(weeks=weeks))
    log.line("decay", f"{len(changed)} notes x{factor:.4f} after {weeks} weeks")
    return len(changed)


def archive_job(project, now: datetime, log) -> int:
    """Fold low-importance, non-confirmed notes into one summary node per type. The originals stay as history."""
    below, days, group_min = (setting(project, k) for k in ("archive_below", "archive_min_age_days", "archive_min_group"))
    groups: dict[str, list[Node]] = defaultdict(list)
    for n in project.list_nodes(types=list(ARCHIVABLE)):
        if (n.status != "confirmed" and n.importance < below and not n.title.startswith("Archived:")
                and (now - _parse(n.created_at)).days >= days):
            groups[n.type].append(n)
    archived = 0
    for type_, members in sorted(groups.items()):
        if len(members) < group_min:
            continue
        summary = Node(
            id=new_id(type_), type=type_, title=f"Archived: {len(members)} low-importance {type_} notes",
            summary=clip("; ".join(m.title for m in members[:12])), status="inferred", importance=0.3,
            body="\n".join(f"{m.id} {m.title}" for m in members),
            extra={"state": "done"} if type_ == "Task" else {})
        project.add_node(summary, [Edge("", m.id, "SUPERSEDES") for m in members])
        stamp = _iso(now)
        for m in members:
            m.valid_until, m.superseded_by = stamp, summary.id
            log.line("archive", f"{m.id} -> {summary.id} ({m.title})")
        project.rewrite_nodes(members)
        archived += len(members)
    return archived


def _pair_id(a: str, b: str) -> str:
    return "mrg_" + hashlib.sha1("|".join(sorted((a, b))).encode(), usedforsecurity=False).hexdigest()[:8]


def _keeper(a: Node, b: Node) -> tuple[Node, Node]:
    keep, drop = sorted((a, b), key=lambda n: (-n.importance, n.created_at, n.id))
    return keep, drop


def dedupe_job(project, ctx: Ctx, dirty: set[str], now: datetime, log) -> tuple[int, int]:
    """Same-type notes at 0.92 similarity or more. Unconfirmed pairs are merged; any pair with a confirmed
    note becomes a proposal for the human."""
    threshold = setting(project, "dedupe_threshold")
    ids, matrix, index = ctx.matrix()
    rows = sorted(index[i] for i in dirty if i in index and i in ctx.by_id)
    path = project.dir / "proposals.json"
    proposals = _load_json(path, [])
    known = {p["id"] for p in proposals}
    seen: set[frozenset] = set()
    gone: set[str] = set()
    merged = proposed = 0
    for start in range(0, len(rows), DEDUPE_CHUNK):
        chunk = rows[start:start + DEDUPE_CHUNK]
        sims = matrix[chunk] @ matrix.T
        for r, row in zip(chunk, sims):
            a = ctx.by_id.get(ids[r])
            if a is None or a.id in gone:
                continue
            for j in np.nonzero(row >= threshold)[0]:
                b = ctx.by_id.get(ids[j])
                if b is None or b.id == a.id or b.type != a.type or b.id in gone:
                    continue
                pair = frozenset((a.id, b.id))
                if pair in seen:
                    continue
                seen.add(pair)
                pid = _pair_id(a.id, b.id)
                if pid in known:
                    continue
                keep, drop = _keeper(a, b)
                similarity = round(float(row[j]), 4)
                if "confirmed" in (a.status, b.status):
                    proposals.append({"id": pid, "keep": keep.id, "drop": drop.id, "similarity": similarity, "status": "open"})
                    known.add(pid)
                    proposed += 1
                    log.line("dedupe", f"proposed {drop.id} -> {keep.id} (similarity {similarity})")
                else:
                    project.merge_nodes(keep.id, drop.id, _iso(now))
                    gone.add(drop.id)
                    merged += 1
                    log.line("merge", f"{drop.id} -> {keep.id} (similarity {similarity}) {drop.title!r}")
    if proposed:
        atomic_write(path, json.dumps(proposals, indent=2))
    return merged, proposed


def apply_proposal(project, proposal_id: str, accept: bool, now: datetime | None = None) -> None:
    """Human decision on a merge proposal (called through review, never from an MCP tool)."""
    path = project.dir / "proposals.json"
    proposals = _load_json(path, [])
    item = next((p for p in proposals if p["id"] == proposal_id and p["status"] == "open"), None)
    if item is None:
        raise UserError(f"no open merge proposal {proposal_id}")
    if accept:
        project.merge_nodes(item["keep"], item["drop"], _iso(now or datetime.now(timezone.utc)))
    item["status"] = "accepted" if accept else "rejected"
    atomic_write(path, json.dumps(proposals, indent=2))
    if accept:
        brief.write_brief(project)


def _llm(project):
    client = ollama.llm_client(project.ollama_cfg()) if not ollama.disabled() else None
    if client is None:
        return None
    model = project.ollama_cfg()["llm_model"]

    def card(members):
        notes = "\n".join(f"- {n.title}: {n.summary[:120]}" for n in members[:8])
        return client.generate_json(
            'Name this group of related project notes. Reply as JSON {"title": "<=8 words", "line": "<=25 words"}.\n' + notes,
            model)
    return card


# ---- the run -------------------------------------------------------------------------------------------------------------
def maintain(project, now: datetime | None = None) -> dict:
    now = now or datetime.now(timezone.utc)
    if now.tzinfo is None:
        now = now.replace(tzinfo=timezone.utc)
    if project.state != "active":
        return {"skipped": f"project is {project.state}; the worker maintains active projects only"}
    with Lock(project) as lock:
        if lock is None:
            return {"skipped": "maintenance is already running for this project"}
        return _run(project, now)


def _run(project, now: datetime) -> dict:
    log = Log(project, now)
    st = _load_json(project.dir / STATE_FILE, {})
    result: dict = {}
    result["access_folded"] = fold_access(project, log)
    result["embedder"], result["embedded"] = embed_job(project, log)
    result["stale"] = stale_job(project, log)
    result["decayed"] = decay_job(project, st, now, log)
    result["archived"] = archive_job(project, now, log)

    ctx = Ctx(project)
    result["merged"], result["proposed"] = dedupe_job(project, ctx, ctx.dirty(st), now, log)
    if result["merged"]:
        ctx = Ctx(project)  # merged duplicates are no longer current
    found = checks.contradictions(project)
    _write_if_changed(project.dir / "contradictions.json", json.dumps(found, indent=2))
    result["contradictions"] = len(found)

    result["clusters"] = cluster.run(project, ctx, st, ctx.dirty(st), _iso(now), log, _llm(project))
    st["fp"] = {n.id: ctx.fps[n.id] for n in ctx.nodes if n.id in ctx.fps}
    # archive and decay may have changed which notes are current; the next run's fingerprints start from here
    st["last_run"] = _iso(now)
    atomic_write(project.dir / STATE_FILE, json.dumps(st))
    brief.write_brief(project)
    log.line("maintain", " ".join(f"{k}={v}" for k, v in result.items() if k != "clusters")
             + f" clusters={result['clusters']['total']}/{result['clusters']['recomputed']}new")
    log.flush()
    return result
