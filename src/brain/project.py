"""One project = one directory, one graph, one vector index, one markdown mirror (R3).

A Project object opens exactly one store. There is no cross-project query anywhere.
"""
import copy
import gc
import re
import secrets
import shutil
import time
import tomllib
from pathlib import Path

from brain import mirror
from brain.errors import EmbedderUnavailable, StateError, UserError, ValidationError
from brain.fsutil import atomic_write, dump_toml
from brain.marker import ensure_gitignore, find_marker, read_marker, remote_hash, write_marker
from brain.models import Edge, Node, now_iso
from brain.paths import brain_home, secure_dir
from brain.redact import redact_node
from brain.registry import Registry
from brain import activity, stores
from brain.graph import GraphStore
from brain.vectors import HashEmbedder, VectorStore

STATES = ("onboarding", "active", "paused")
MODES = ("confirm", "auto")
DEFAULT_CAPS = {"l0": 600, "l1": 300, "l2": 1200, "l3": 400, "check_before": 500, "status": 80, "schemas": 1500}
DEFAULT_WEIGHTS = {"semantic": 0.40, "keyword": 0.20, "graph_proximity": 0.20, "recency": 0.10, "importance": 0.10}


def slug(name: str) -> str:
    return re.sub(r"[^a-z0-9]+", "-", name.lower()).strip("-") or "project"


class Project:
    def __init__(self, home: Path, pid: str, folder: Path | None = None):
        self.home = Path(home)
        self.id = pid
        self.dir = self.home / "projects" / pid
        self.folder = Path(folder) if folder else None
        if not (self.dir / "meta.toml").is_file():
            raise UserError(f"no store for project {pid} (expected {self.dir}); run 'brain rebuild' or restore it")
        self._graph = self._vectors = None
        self._meta_cache = None
        self._embedder_cache = None

    # ---- opening / creating ------------------------------------------------------
    @classmethod
    def open_from_cwd(cls, cwd: Path) -> "Project | None":
        """The project for this folder, or None when untracked. Creates nothing (R1)."""
        marker = find_marker(cwd)
        if marker is None:
            return None
        data = read_marker(marker)
        folder = marker.parent.parent
        project = cls(brain_home(), data["id"], folder)
        reg = Registry.open(project.home)
        if reg is not None:  # advisory: remember where this project lives now
            if reg.get(project.id):
                reg.add_path(project.id, folder)
            reg.close()
        return project

    @classmethod
    def create(cls, home: Path, registry: Registry, name: str, folder: Path, mode: str = "confirm") -> "Project":
        if registry.name_taken(name):
            raise UserError(f"a project named {name!r} already exists")
        pid = f"{slug(name)}-{secrets.token_hex(3)}"
        pdir = Path(home) / "projects" / pid
        secure_dir(Path(home))
        secure_dir(pdir)
        try:
            meta = {"state": "onboarding", "capture_mode": mode, "baseline": "", "created_at": now_iso(),
                    "embedder": "hash", "embedder_preference": "auto", "vector_dim": HashEmbedder().dim,
                    "vector_store": stores.default_vector_kind(),
                    "caps": DEFAULT_CAPS, "weights": DEFAULT_WEIGHTS}
            atomic_write(pdir / "meta.toml", dump_toml(meta))
            for sub in ("notes",):
                (pdir / sub).mkdir(exist_ok=True)
            registry.add_project(pid, name, "onboarding", folder, remote_hash(folder))
            write_marker(folder, pid, name)
            ensure_gitignore(folder)
        except Exception:
            shutil.rmtree(pdir, ignore_errors=True)
            raise
        return cls(home, pid, folder)

    # ---- metadata ------------------------------------------------------------------
    @property
    def meta(self) -> dict:
        """meta.toml, re-read only when the file changes (it is consulted on every tool call)."""
        path = self.dir / "meta.toml"
        st = path.stat()
        key = (st.st_mtime_ns, st.st_size)
        if self._meta_cache is None or self._meta_cache[0] != key:
            self._meta_cache = (key, tomllib.loads(path.read_text(encoding="utf-8")))
        return self._meta_cache[1]

    def _save_meta(self, **changes) -> None:
        meta = copy.deepcopy(self.meta)
        meta.update(changes)
        atomic_write(self.dir / "meta.toml", dump_toml(meta))

    # ---- embedders ---------------------------------------------------------------------
    def ollama_cfg(self) -> dict:
        from brain.ollama import DEFAULTS
        return {**DEFAULTS, **self.meta.get("ollama", {})}

    def set_ollama(self, **settings) -> None:
        """Point this project at a local Ollama (host must be loopback) and/or choose models."""
        self._save_meta(ollama={**self.meta.get("ollama", {}), **settings})

    @property
    def embedder(self):
        """The embedder the vector index was built with. Queries must use the same one."""
        spec = (self.meta.get("embedder", "hash"), self.meta.get("vector_dim", HashEmbedder().dim),
                tuple(sorted(self.ollama_cfg().items())))
        if self._embedder_cache is None or self._embedder_cache[0] != spec:
            if spec[0] == "ollama":
                from brain.ollama import OllamaClient, OllamaEmbedder
                cfg = self.ollama_cfg()
                emb = OllamaEmbedder(OllamaClient(cfg["host"], cfg["port"]), cfg["embed_model"], int(spec[1]))
            else:
                emb = HashEmbedder()
            self._embedder_cache = (spec, emb)
        return self._embedder_cache[1]

    def embed_nodes(self, nodes: list[Node]) -> list[tuple[str, list[float]]]:
        """(id, vector) pairs. If the embedder is unreachable returns [] and the worker's embed job fills in later."""
        if not nodes:
            return []
        try:
            vecs = self.embedder.embed_many([self._embed_text(n) for n in nodes])
        except EmbedderUnavailable:
            return []
        return [(n.id, v) for n, v in zip(nodes, vecs)]

    def try_embed_query(self, text: str) -> list[float] | None:
        try:
            return self.embedder.embed(text)
        except EmbedderUnavailable:
            return None

    def missing_vector_ids(self) -> list[str]:
        have = self.vectors.ids()
        return [n.id for n in self.graph.list_nodes(include_history=True) if n.id not in have]

    @property
    def state(self) -> str:
        return self.meta["state"]

    @property
    def mode(self) -> str:
        return self.meta["capture_mode"]

    @property
    def name(self) -> str:
        if self.folder:
            try:
                return read_marker(self.folder / ".brain" / "project.toml")["name"]
            except UserError:
                pass
        reg = Registry.open(self.home)
        row = reg.get(self.id) if reg else None
        if reg:
            reg.close()
        return row["name"] if row else self.id

    def set_state(self, state: str) -> None:
        """Human-only transition (CLI / viewer). No MCP tool calls this (R2, R9)."""
        if state not in STATES:
            raise ValidationError(f"state must be one of {STATES}")
        self._save_meta(state=state)
        activity.log(self, "state", to=state)
        reg = Registry.open(self.home)
        if reg:
            reg.set_state(self.id, state)
            reg.close()

    def set_mode(self, mode: str) -> None:
        if mode not in MODES:
            raise ValidationError(f"mode must be one of {MODES}")
        self._save_meta(capture_mode=mode)
        activity.log(self, "mode", to=mode)

    # ---- stores (opened lazily) -----------------------------------------------------
    @property
    def graph(self) -> GraphStore:
        if self._graph is None:
            self._graph = stores.open_graph(self.dir / "graph.sqlite", self.meta.get("graph_store", "sqlite"))
        return self._graph

    @property
    def vectors(self) -> VectorStore:
        if self._vectors is None:
            kind = self.vector_kind
            self._vectors = stores.open_vectors(stores.vector_path(self.dir, kind), self.embedder.dim, kind)
        return self._vectors

    def close(self) -> None:
        if self._graph is not None:
            self._graph.close()
        if self._vectors is not None:
            self._vectors.close()
        self._graph = self._vectors = None
        gc.collect()  # lets Windows release memory-mapped vector files

    # ---- writes (R9: only when active) -------------------------------------------------
    def _require_writable(self) -> None:
        if self.state != "active":
            raise StateError(f"project is {self.state}; writes are rejected")

    @staticmethod
    def _embed_text(node: Node) -> str:
        return f"{node.title}. {node.summary}"

    def _store(self, node: Node, edges: list[Edge]) -> None:
        """Markdown first (source of truth), then graph, then vectors."""
        mirror.write_node(self.dir / "notes", node, edges)
        self.graph.put_node(node)
        for e in edges:
            self.graph.put_edge(e)
        self.vectors.upsert_many(self.embed_nodes([node]))

    def rewrite_nodes(self, nodes: list[Node], embed: bool = False) -> None:
        """Worker-side change to existing nodes (cluster ids, importance, access, validity). The markdown is
        written first, then the graph; vectors only when the text changed. Callers hold the active-state check."""
        for node in nodes:
            node.validate()
            mirror.write_node(self.dir / "notes", node, self.graph.edges_from(node.id))
        self.graph.put_nodes(nodes)
        if embed:
            self.vectors.upsert_many(self.embed_nodes(nodes))

    def merge_nodes(self, keep_id: str, drop_id: str, when: str | None = None) -> None:
        """Fold a duplicate into the node that stays: the duplicate gets valid_until and the survivor SUPERSEDES it.
        Nothing is deleted, so a rebuild reproduces the same state."""
        keep, drop = self.graph.get_node(keep_id), self.graph.get_node(drop_id)
        if keep is None or drop is None or not drop.is_current:
            raise ValidationError("both nodes must exist and the duplicate must be current")
        self.graph.put_edge(Edge(keep.id, drop.id, "SUPERSEDES"))
        drop.valid_until, drop.superseded_by = when or now_iso(), keep.id
        self.rewrite_nodes([keep, drop])

    def add_node(self, node: Node, edges: list[Edge] | tuple = ()) -> Node:
        self._require_writable()
        if self.graph.get_node(node.id):
            raise ValidationError(f"{node.id} already exists")
        redact_node(node)
        node.validate()
        new_edges = []
        for e in edges:
            e.src = node.id
            e.validate()
            if not self.graph.get_node(e.dst):
                raise ValidationError(f"edge target {e.dst} does not exist in this project")
            new_edges.append(e)
        self._store(node, new_edges)
        return node

    def refresh(self) -> dict:
        from brain import refresh
        if self.folder is None:
            raise UserError("this project's folder is unknown; run refresh from inside it")
        return refresh.refresh(self)

    def add_many(self, items: list[tuple[Node, list[Edge]]], force: bool = False) -> int:
        """Bulk insert (onboarding commit, refresh, fixtures). Validates everything before writing anything.

        `force` skips the state gate and is used only by the human-approved onboarding commit.
        """
        if not force:
            self._require_writable()
        batch = {n.id for n, _ in items}
        if len(batch) != len(items):  # a duplicate would silently replace the earlier note
            raise ValidationError("two notes in one batch share an id")
        prepared = []
        for node, edges in items:
            if node.id in batch and self.graph.get_node(node.id):
                raise ValidationError(f"{node.id} already exists")
            redact_node(node)
            node.validate()
            for e in edges:
                e.src = node.id
                e.validate()
                if e.dst not in batch and not self.graph.get_node(e.dst):
                    raise ValidationError(f"edge target {e.dst} does not exist in this project")
            prepared.append((node, edges))
        for node, edges in prepared:
            mirror.write_node(self.dir / "notes", node, edges)
        self.graph.put_nodes([n for n, _ in prepared])
        self.graph.put_edges([e for _, es in prepared for e in es])
        self.vectors.upsert_many(self.embed_nodes([n for n, _ in prepared]))
        return len(prepared)

    def update_node(self, node: Node) -> Node:
        self._require_writable()
        if not self.graph.get_node(node.id):
            raise ValidationError(f"{node.id} does not exist")
        redact_node(node)
        node.validate()
        self._store(node, self.graph.edges_from(node.id))
        return node

    def supersede(self, old_id: str, new: Node, edges: list[Edge] | tuple = ()) -> Node:
        """Nothing current is deleted: the old node gets valid_until and a SUPERSEDES edge points at it."""
        self._require_writable()
        old = self.graph.get_node(old_id)
        if old is None or not old.is_current:
            raise ValidationError(f"{old_id} is not a current node")
        self.add_node(new, [*edges, Edge(new.id, old_id, "SUPERSEDES")])
        old.valid_until, old.superseded_by = now_iso(), new.id
        self._store(old, self.graph.edges_from(old.id))
        return new

    # ---- pending queue (human approval only) -------------------------------------------------------
    def pending_ids(self) -> list[str]:
        from brain import pending
        return pending.ids(self)

    def pending_count(self) -> int:
        return len(self.pending_ids())

    def approve_pending(self, item_id: str) -> Node:
        from brain import brief, pending
        node = pending.approve(self, item_id)
        brief.write_brief(self)
        return node

    def reject_pending(self, item_id: str) -> None:
        from brain import pending
        pending.reject(self, item_id)

    # ---- reads ----------------------------------------------------------------------------
    def get_node(self, node_id: str) -> Node | None:
        return self.graph.get_node(node_id)

    def list_nodes(self, types=None, statuses=None, include_history: bool = False, limit: int = -1) -> list[Node]:
        return self.graph.list_nodes(types, statuses, include_history, limit)

    def counts(self) -> dict:
        return self.graph.counts()

    def search_vectors(self, query: str, k: int = 5, include_history: bool = False) -> list[tuple[Node, float]]:
        vec = self.try_embed_query(query)
        if vec is None:  # the embedder is unreachable: no semantic hits, keyword search still works
            return []
        hits = self.vectors.search(vec, k if include_history else k * 3)
        out = []
        for node_id, score in hits:
            node = self.graph.get_node(node_id)
            if node and (include_history or node.is_current):
                out.append((node, score))
        return out[:k]

    # ---- rebuild from markdown (R8) -----------------------------------------------------------
    @property
    def vector_kind(self) -> str:
        return self.meta.get("vector_store", stores.LEGACY_VECTOR_STORE)

    def _discard_other_vector_backends(self) -> None:
        """After switching backend, remove the old one's files. Best effort: on Windows a file another process
        (an editor's server) still holds open cannot be deleted, and a leftover is harmless because it is never read."""
        self.close()
        for kind in stores.VECTOR_STORES:
            path = stores.vector_path(self.dir, kind)
            if kind == self.vector_kind:
                continue
            try:
                self._remove_tree(path) if path.is_dir() else path.unlink(missing_ok=True)
            except OSError:
                pass

    def rebuild(self, vector_store: str | None = None) -> dict:
        """Recreate graph and vectors from the markdown. Stores are emptied in place rather than deleted, so a
        running MCP server that holds them open (Windows cannot delete open files) is not broken by it."""
        switched = False
        if vector_store is not None:
            if vector_store not in stores.VECTOR_STORES:
                raise ValidationError(f"vector store must be one of {sorted(stores.VECTOR_STORES)}")
            switched = vector_store != self.vector_kind
            self._save_meta(vector_store=vector_store)
        self.close()
        for leftover in self.dir.rglob("*.tmp"):  # a process killed between write and rename leaves one of these
            if "vectors" not in leftover.parts:
                leftover.unlink(missing_ok=True)
        self.graph.clear()
        self.vectors.reset(self.embedder.dim)
        if switched:
            self._discard_other_vector_backends()
        parsed, errors = [], []
        for path in mirror.iter_notes(self.dir / "notes"):
            try:
                parsed.append(mirror.read_node(path))
            except ValidationError as e:
                errors.append(str(e))
        nodes = [n for n, _ in parsed]
        self.graph.put_nodes(nodes)
        self.vectors.upsert_many(self.embed_nodes(nodes))
        known = {n.id for n in nodes}
        good = []
        for _, edges in parsed:
            for e in edges:
                if e.dst in known:
                    good.append(e)
                else:
                    errors.append(f"edge {e.src}->{e.dst}: target missing")
        self.graph.put_edges(good)
        activity.log(self, "rebuild", nodes=len(nodes), skipped=len(errors))
        return {**self.counts(), "errors": errors}

    # ---- forgetting (human only) ------------------------------------------------------------------
    @staticmethod
    def _remove_tree(path: Path) -> None:
        for attempt in range(5):  # Windows may hold vector files briefly
            try:
                shutil.rmtree(path)
                return
            except FileNotFoundError:
                return
            except OSError:
                gc.collect()
                time.sleep(0.2 * (attempt + 1))
        shutil.rmtree(path)

    def forget(self, registry: Registry | None) -> None:
        """Delete the store and every marker pointing at it, leaving only a content-free tombstone."""
        self.close()
        paths = {Path(p) for p in (registry.get(self.id) or {}).get("paths", [])}
        if self.folder:
            paths.add(self.folder.resolve())
        for folder in paths:
            m = folder / ".brain" / "project.toml"
            try:
                if m.is_file() and read_marker(m)["id"] == self.id:
                    m.unlink()
                    (folder / ".brain" / "BRIEF.md").unlink(missing_ok=True)
                    try:
                        (folder / ".brain").rmdir()
                    except OSError:
                        pass  # not empty (e.g. ignore file): leave it
            except UserError:
                pass
        self._remove_tree(self.dir)
        if registry:
            registry.remove(self.id)
