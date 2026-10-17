"""Hybrid search ranking (PRD section 6):
score = 0.40 semantic + 0.20 keyword + 0.20 graph_proximity + 0.10 recency + 0.10 importance
Weights come from meta.toml so they can be tuned without code changes.
"""
import math
import re
from collections import Counter

from brain.brief import _days_old, current_task
from brain.models import Node

_WORD = re.compile(r"[a-z0-9_]+")
POOL = 50  # candidates taken from each of the vector and keyword indexes


def _tok(text: str) -> list[str]:
    return _WORD.findall(text.lower())


class BM25:
    def __init__(self, nodes: list[Node], k1: float = 1.5, b: float = 0.75):
        self.ids = [n.id for n in nodes]
        self.docs = [Counter(_tok(f"{n.title} {n.summary}")) for n in nodes]
        self.lens = [sum(d.values()) for d in self.docs]
        self.avg = (sum(self.lens) / len(self.lens)) if self.lens else 1.0
        self.df = Counter(t for d in self.docs for t in d)
        self.k1, self.b = k1, b

    def scores(self, query: str) -> dict[str, float]:
        out: dict[str, float] = {}
        n = len(self.docs)
        for term in set(_tok(query)):
            df = self.df.get(term)
            if not df:
                continue
            idf = math.log(1 + (n - df + 0.5) / (df + 0.5))
            for i, d in enumerate(self.docs):
                tf = d.get(term)
                if tf:
                    denom = tf + self.k1 * (1 - self.b + self.b * self.lens[i] / self.avg)
                    out[self.ids[i]] = out.get(self.ids[i], 0.0) + idf * tf * (self.k1 + 1) / denom
        return out


def covers(paths: list[str], file: str) -> bool:
    file = norm_path(file)
    for p in paths:
        p = norm_path(p).rstrip("/")
        if p and (file == p or file.startswith(p + "/")):
            return True
    return False


def norm_path(path: str) -> str:
    path = path.replace("\\", "/")
    return path[2:] if path.startswith("./") else path


def seeds_for(project, touched: list[str]) -> set[str]:
    """Nodes the session is working near: the current task plus anything linked to files touched so far."""
    seeds = set()
    task = current_task(project)
    if task:
        seeds.add(task.id)
    if touched:
        for comp in project.list_nodes(types=["Component"]):
            if any(covers(comp.extra.get("paths", []), f) for f in touched):
                seeds.add(comp.id)
    return seeds


def _bm25(project) -> BM25:
    """Cached per project, keyed by the graph file's stamp so writes from other processes invalidate it."""
    st = (project.dir / "graph.sqlite").stat()
    key = (st.st_mtime_ns, st.st_size)
    cached = getattr(project, "_bm25", None)
    if cached and cached[0] == key:
        return cached[1]
    index = BM25(project.list_nodes(include_history=True))
    project._bm25 = (key, index)
    return index


def search(project, query: str, k: int = 5, kinds=None, include_history: bool = False,
           touched: list[str] | None = None) -> list[tuple[Node, float]]:
    w = project.meta["weights"]
    kinds = set(kinds) if kinds else None
    sem = {}
    qvec = project.try_embed_query(query)
    for node_id, score in (project.vectors.search(qvec, POOL) if qvec is not None else []):
        sem[node_id] = max(0.0, min(1.0, score))
    kw_all = _bm25(project).scores(query)
    kw_top = dict(sorted(kw_all.items(), key=lambda kv: -kv[1])[:POOL])
    top_kw = max(kw_top.values(), default=1.0) or 1.0

    seeds = seeds_for(project, touched or [])
    seed_nbrs = set()
    for s in seeds:
        seed_nbrs |= {e.dst for e in project.graph.edges_from(s)} | {e.src for e in project.graph.edges_to(s)}

    ranked = []
    for node_id in set(sem) | set(kw_top):
        node = project.graph.get_node(node_id)
        if node is None or (not include_history and not node.is_current) or (kinds and node.type not in kinds):
            continue
        nbrs = {e.dst for e in project.graph.edges_from(node_id)} | {e.src for e in project.graph.edges_to(node_id)}
        if node_id in seeds or node_id in seed_nbrs:
            prox = 1.0
        elif nbrs & seed_nbrs or nbrs & seeds:
            prox = 0.5
        else:
            prox = 0.0
        score = (w["semantic"] * sem.get(node_id, 0.0) + w["keyword"] * kw_top.get(node_id, 0.0) / top_kw
                 + w["graph_proximity"] * prox + w["recency"] / (1 + _days_old(node) / 30)
                 + w["importance"] * node.importance)
        ranked.append((node, score))
    ranked.sort(key=lambda ns: (-ns[1], ns[0].id))
    return ranked[:k]
