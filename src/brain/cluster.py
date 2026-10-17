"""Incremental community detection and cluster cards (PRD sections 6 and 11).

Leiden over the typed graph (Louvain if Leiden is unavailable), edge weights by type. Only clusters whose
nodes changed are recomputed, so the cost grows with the change, not with the project size. Embedding
similarity adds weak edges for this run only; they are never stored (RELATES_TO is "used by clustering only").
"""
import hashlib
import json
import random

import numpy as np

from brain.fsutil import atomic_write

EDGE_WEIGHT = {"TOUCHES": 3.0, "DEPENDS_ON": 3.0, "PART_OF": 2.0, "DECIDED_BECAUSE": 2.0, "CAUSED_BY": 2.0,
               "FIXED_BY": 2.0, "BLOCKS": 2.0, "RELATES_TO": 1.0, "SUPERSEDES": 0.5}
SIM_WEIGHT = 1.0
SIM_THRESHOLD = 0.5
SIM_NEIGHBORS = 3
MIN_SIZE = 3
CARD_LINE_CHARS = 240
CHUNK = 1000


def cluster_id(members) -> str:
    return "cl_" + hashlib.sha1("|".join(sorted(members)).encode(), usedforsecurity=False).hexdigest()[:8]


def _similar_pairs(rows: np.ndarray, threshold: float, k: int) -> set[tuple[int, int]]:
    """Each row's k nearest rows at or above the threshold, as index pairs."""
    n = rows.shape[0]
    pairs: set[tuple[int, int]] = set()
    if n < 2:
        return pairs
    for start in range(0, n, CHUNK):
        sims = rows[start:start + CHUNK] @ rows.T
        for r in range(sims.shape[0]):
            i = start + r
            sims[r, i] = -1.0
            top = np.argpartition(-sims[r], k)[:k] if n > k + 1 else range(n)
            for j in top:
                if j != i and sims[r, j] >= threshold:
                    pairs.add((min(i, j), max(i, j)))
    return pairs


def communities(n: int, edges: dict[tuple[int, int], float]) -> list[list[int]]:
    import igraph as ig

    g = ig.Graph(n=n, edges=list(edges))
    g.es["weight"] = list(edges.values())
    ig.set_random_number_generator(random.Random(7))  # nosec B311: a layout seed, not a secret; same graph, same answer
    try:
        membership = g.community_leiden(objective_function="modularity", weights="weight", n_iterations=-1).membership
    except Exception:  # an igraph build without Leiden: Louvain is the PRD's fallback
        membership = g.community_multilevel(weights="weight").membership
    groups: dict[int, list[int]] = {}
    for i, m in enumerate(membership):
        groups.setdefault(m, []).append(i)
    return list(groups.values())


def _title(nodes) -> str:
    return " ".join(" / ".join(n.title for n in nodes[:3]).split()[:12])[:90]


def make_card(members, llm=None) -> dict:
    """Title and one line, about 100 tokens at most. A language model only words it; the template always works."""
    ordered = sorted(members, key=lambda n: (-n.importance, n.id))
    card = {"title": _title(ordered),
            "line": (f"{len(ordered)} notes: " + "; ".join(n.title for n in ordered[:5]))[:CARD_LINE_CHARS]}
    if llm is not None:
        try:
            data = llm(ordered)
        except Exception:
            data = None
        if (isinstance(data, dict) and isinstance(data.get("title"), str) and isinstance(data.get("line"), str)
                and 0 < len(data["title"].split()) <= 12 and 0 < len(data["line"]) <= CARD_LINE_CHARS):
            card = {"title": data["title"].strip(), "line": data["line"].strip()}
    return card


def run(project, ctx, st: dict, dirty: set[str], now_iso: str, log, llm=None) -> dict:
    assign: dict = st.setdefault("assign", {})
    clusters: dict = st.setdefault("clusters", {})
    cur = ctx.by_id
    removed = {i for i in assign if i not in cur}
    first = not st.get("clustered")
    if not first and not dirty and not removed:
        return {"total": len(clusters), "recomputed": 0, "assigned": 0}

    work: set[str]
    affected: set[str] = set()
    if first:
        work = set(cur)
    else:
        seeds = {i for i in dirty if i in cur}
        for i in dirty | removed:
            if i in assign:
                affected.add(assign[i])
        near = set()
        for i in seeds:
            near |= ctx.neighbors(i)
        ids, matrix, index = ctx.matrix()
        rows = [index[i] for i in seeds if i in index]
        if rows:
            for r, pair_row in zip(rows, matrix[rows] @ matrix.T):
                pair_row[r] = -1.0
                for j in np.argpartition(-pair_row, min(SIM_NEIGHBORS, len(ids) - 1))[:SIM_NEIGHBORS]:
                    if pair_row[j] >= SIM_THRESHOLD and ids[j] in cur:
                        near.add(ids[j])
        for i in near:
            if i in assign:
                affected.add(assign[i])
        work = {i for i, cid in assign.items() if cid in affected and i in cur} | seeds
        work |= {i for i in near if i not in assign and i in cur}  # unclustered neighbours may join

    order = sorted(work)
    index_in_work = {i: n for n, i in enumerate(order)}
    edges: dict[tuple[int, int], float] = {}
    for i in order:
        for etype, dst in ctx.out.get(i, ()):
            j = index_in_work.get(dst)
            if j is not None and j != index_in_work[i]:
                key = (min(index_in_work[i], j), max(index_in_work[i], j))
                edges[key] = edges.get(key, 0.0) + EDGE_WEIGHT.get(etype, 1.0)
    rows_w = ctx.rows(order)
    for key in _similar_pairs(rows_w, SIM_THRESHOLD, SIM_NEIGHBORS):
        edges[key] = edges.get(key, 0.0) + SIM_WEIGHT

    new_assign: dict[str, str | None] = {i: None for i in order}
    new_clusters: dict[str, list[str]] = {}
    for group in (communities(len(order), edges) if order else []):
        if len(group) >= MIN_SIZE:
            members = sorted(order[g] for g in group)
            cid = cluster_id(members)
            new_clusters[cid] = members
            for m in members:
                new_assign[m] = cid

    old_cids = {assign[i] for i in work if i in assign} | affected
    for cid in old_cids:
        if cid not in new_clusters:
            clusters.pop(cid, None)
    recomputed = 0
    for cid, members in new_clusters.items():
        card_fp = hashlib.sha1("|".join(f"{m}:{ctx.fps[m]}" for m in members).encode(), usedforsecurity=False).hexdigest()
        old = clusters.get(cid)
        if old and old.get("card_fp") == card_fp:
            continue  # same members, same content: keep the card as it is
        card = make_card([cur[m] for m in members], llm)
        clusters[cid] = {"members": members, "size": len(members), "card_fp": card_fp, "generated_at": now_iso, **card}
        recomputed += 1
        log.line("cluster", f"{cid} size={len(members)} title={card['title']!r}")

    changed = []
    for i, cid in new_assign.items():
        node = cur[i]
        if node.cluster_id != cid:
            node.cluster_id = cid
            changed.append(node)
        if cid is None:
            assign.pop(i, None)
        else:
            assign[i] = cid
    for i in removed:
        assign.pop(i, None)
    if changed:
        project.rewrite_nodes(changed)
    st["clustered"] = True

    cards = [{"id": cid, "title": c["title"], "line": c["line"], "size": c["size"]}
             for cid, c in sorted(clusters.items(), key=lambda kv: (-kv[1]["size"], kv[0]))]
    text = json.dumps(cards, indent=2, ensure_ascii=False)
    path = project.dir / "clusters.json"
    if not path.is_file() or path.read_text(encoding="utf-8") != text:
        atomic_write(path, text)
    return {"total": len(clusters), "recomputed": recomputed, "assigned": len(changed)}
