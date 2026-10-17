"""The seam between Brain and its storage backends (PRD section 12: storage sits behind interfaces).

Projects open their stores only through here, so a different graph or vector backend is a new entry in these tables
plus a `graph_store` / `vector_store` line in meta.toml. Nothing else changes.

Vectors: new projects use sqlite-vec when this Python's SQLite can load it (small, keeps the server well under its
150 MB idle target) and LanceDB otherwise. A project without a `vector_store` line was made before that choice and
stays on LanceDB. `BRAIN_VECTOR_STORE=lance|sqlite-vec` overrides the default for new projects.
"""
import functools
import os
from pathlib import Path

from brain.errors import UserError
from brain.graph import GraphStore, SqliteGraphStore
from brain.vectors import LanceVectorStore, SqliteVecStore, VectorStore

GRAPH_STORES = {"sqlite": SqliteGraphStore}
VECTOR_STORES = {"lance": LanceVectorStore, "sqlite-vec": SqliteVecStore}
LEGACY_VECTOR_STORE = "lance"


def open_graph(path: Path, kind: str = "sqlite") -> GraphStore:
    factory = GRAPH_STORES.get(kind)
    if factory is None:
        raise UserError(f"unknown graph store {kind!r}; available: {sorted(GRAPH_STORES)}")
    return factory(path)


def vector_path(project_dir: Path, kind: str) -> Path:
    """Where a backend keeps its files: a folder for LanceDB, one file for sqlite-vec."""
    return project_dir / ("vectors.sqlite" if kind == "sqlite-vec" else "vectors")


def open_vectors(path: Path, dim: int, kind: str = LEGACY_VECTOR_STORE) -> VectorStore:
    factory = VECTOR_STORES.get(kind)
    if factory is None:
        raise UserError(f"unknown vector store {kind!r}; available: {sorted(VECTOR_STORES)}")
    return factory(path, dim)


@functools.lru_cache(maxsize=1)
def sqlite_vec_available() -> bool:
    """True when the extension imports and this Python's SQLite is allowed to load it."""
    return SqliteVecStore.available()


def default_vector_kind() -> str:
    chosen = os.environ.get("BRAIN_VECTOR_STORE")
    if chosen:
        if chosen not in VECTOR_STORES:
            raise UserError(f"BRAIN_VECTOR_STORE must be one of {sorted(VECTOR_STORES)}")
        return chosen
    return "sqlite-vec" if sqlite_vec_available() else "lance"
