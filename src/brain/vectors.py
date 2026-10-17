"""VectorStore interface, LanceDB backend and a bundled local embedder.

HashEmbedder is a deterministic feature-hashing embedder: no model download, no network.
The Ollama and ONNX embedders arrive with the worker (P5); the interface does not change.
"""
import hashlib
import math
import re
from abc import ABC, abstractmethod
from pathlib import Path

DIM = 256
_WORD = re.compile(r"[a-z0-9_]+")


class Embedder(ABC):
    dim: int

    @abstractmethod
    def embed(self, text: str) -> list[float]: ...

    def embed_many(self, texts: list[str]) -> list[list[float]]:
        return [self.embed(t) for t in texts]


class HashEmbedder(Embedder):
    def __init__(self, dim: int = DIM):
        self.dim = dim

    def embed(self, text: str) -> list[float]:
        vec = [0.0] * self.dim
        words = _WORD.findall(text.lower())
        for tok in words + [f"{a}_{b}" for a, b in zip(words, words[1:])]:
            h = hashlib.blake2b(tok.encode(), digest_size=8).digest()
            idx = int.from_bytes(h[:4], "little") % self.dim
            vec[idx] += 1.0 if h[4] & 1 else -1.0
        norm = math.sqrt(sum(v * v for v in vec))
        return [v / norm for v in vec] if norm else vec


class VectorStore(ABC):
    @abstractmethod
    def upsert(self, node_id: str, vector: list[float]) -> None: ...
    def upsert_many(self, items: list[tuple[str, list[float]]]) -> None:
        for node_id, vec in items:
            self.upsert(node_id, vec)

    @abstractmethod
    def delete(self, node_id: str) -> None: ...
    @abstractmethod
    def search(self, vector: list[float], k: int) -> list[tuple[str, float]]: ...
    @abstractmethod
    def count(self) -> int: ...
    @abstractmethod
    def ids(self) -> set[str]: ...
    @abstractmethod
    def all_vectors(self) -> tuple[list[str], "object"]:
        """(ids, float32 matrix with one row per id), for the worker's similarity jobs."""
    @abstractmethod
    def reset(self, dim: int) -> None:
        """Empty the index and set its dimension, in place (no file is deleted, so open handles keep working)."""
    def close(self) -> None:
        pass


class LanceVectorStore(VectorStore):
    TABLE = "nodes"

    def __init__(self, path: Path, dim: int = DIM):
        try:
            import lancedb  # imported lazily: heavy, and untracked folders must stay fast (R1)
            import pyarrow as pa
        except ImportError as e:
            from brain.errors import UserError

            raise UserError("this project keeps its vectors in LanceDB, which is not installed here; run "
                            "'brain rebuild --vector-store sqlite-vec' to move it, or install the 'lance' extra") from e

        from datetime import timedelta

        Path(path).mkdir(parents=True, exist_ok=True)
        # strong consistency: another process (the CLI worker) may have written since this table was opened
        self.db = lancedb.connect(str(path), read_consistency_interval=timedelta(0))
        self.dim = dim
        schema = pa.schema([pa.field("id", pa.string()), pa.field("vector", pa.list_(pa.float32(), dim))])
        self.table = self.db.create_table(self.TABLE, schema=schema, exist_ok=True)

    def upsert(self, node_id: str, vector: list[float]) -> None:
        self.table.delete(f"id = '{node_id}'")  # ids are validated against ID_RE, so quoting is safe
        self.table.add([{"id": node_id, "vector": vector}])

    def upsert_many(self, items: list[tuple[str, list[float]]]) -> None:
        if not items:
            return
        if self.count():
            ids = [i for i, _ in items]
            for start in range(0, len(ids), 500):
                quoted = ",".join(f"'{i}'" for i in ids[start:start + 500])
                self.table.delete(f"id IN ({quoted})")
        self.table.add([{"id": i, "vector": v} for i, v in items])

    def delete(self, node_id: str) -> None:
        self.table.delete(f"id = '{node_id}'")

    def search(self, vector: list[float], k: int) -> list[tuple[str, float]]:
        if k <= 0 or not any(vector) or self.count() == 0:
            return []
        rows = self.table.search(vector).metric("cosine").limit(k).to_list()
        return [(r["id"], 1.0 - float(r["_distance"])) for r in rows]

    def count(self) -> int:
        return self.table.count_rows()

    def reset(self, dim: int) -> None:
        import pyarrow as pa

        self.dim = int(dim)
        self.db.drop_table(self.TABLE, ignore_missing=True)
        schema = pa.schema([pa.field("id", pa.string()), pa.field("vector", pa.list_(pa.float32(), self.dim))])
        self.table = self.db.create_table(self.TABLE, schema=schema)

    def ids(self) -> set[str]:
        if self.count() == 0:
            return set()
        return set(self.table.to_arrow().column("id").to_pylist())

    def all_vectors(self):
        import numpy as np

        if self.count() == 0:
            return [], np.zeros((0, self.dim), dtype=np.float32)
        tbl = self.table.to_arrow()
        ids = tbl.column("id").to_pylist()
        flat = tbl.column("vector").combine_chunks().values.to_numpy(zero_copy_only=False)
        return ids, np.asarray(flat, dtype=np.float32).reshape(len(ids), self.dim)


class SqliteVecStore(VectorStore):
    """Vectors in one SQLite file through the sqlite-vec extension (the PRD's named fallback for LanceDB).

    It is the default for new projects because the extension is a few megabytes where LanceDB's engine is tens of
    megabytes, which is what keeps the MCP server inside its 150 MB idle target. Cosine distance, brute-force KNN.
    """

    def __init__(self, path: Path, dim: int = DIM):
        import sqlite3

        import sqlite_vec

        from brain.errors import UserError

        self.dim = int(dim)
        self.path = Path(path)
        # same threading rule as the graph store: the MCP server calls from worker threads under one lock
        self.conn = sqlite3.connect(self.path, check_same_thread=False, timeout=15)
        try:
            self.conn.enable_load_extension(True)
            sqlite_vec.load(self.conn)
            self.conn.enable_load_extension(False)
        except (AttributeError, sqlite3.OperationalError) as e:
            self.conn.close()
            raise UserError(f"this Python's SQLite cannot load the sqlite-vec extension ({e}); "
                            "set vector_store = \"lance\" in the project's meta.toml") from e
        self.conn.executescript(
            "CREATE TABLE IF NOT EXISTS ids(rowid INTEGER PRIMARY KEY, id TEXT UNIQUE NOT NULL);"
            f"CREATE VIRTUAL TABLE IF NOT EXISTS vec USING vec0(embedding float[{self.dim}] distance_metric=cosine);")

    @staticmethod
    def available() -> bool:
        """True when the extension imports and this Python's SQLite is allowed to load it."""
        try:
            import sqlite3

            import sqlite_vec

            conn = sqlite3.connect(":memory:")
            conn.enable_load_extension(True)
            sqlite_vec.load(conn)
            conn.close()
            return True
        except Exception:
            return False

    def reset(self, dim: int) -> None:
        self.dim = int(dim)
        with self.conn:
            self.conn.execute("DROP TABLE IF EXISTS vec")
            self.conn.execute("DELETE FROM ids")
            self.conn.execute(f"CREATE VIRTUAL TABLE vec USING vec0(embedding float[{self.dim}] distance_metric=cosine)")

    def _blob(self, vector: list[float]) -> bytes:
        from array import array

        if len(vector) != self.dim:
            raise ValueError(f"vector has {len(vector)} values, this index holds {self.dim}")
        return array("f", vector).tobytes()

    def upsert(self, node_id: str, vector: list[float]) -> None:
        self.upsert_many([(node_id, vector)])

    def upsert_many(self, items: list[tuple[str, list[float]]]) -> None:
        with self.conn:  # one transaction: a killed process leaves the old state, never a half-written one
            for node_id, vector in items:
                self.conn.execute("INSERT OR IGNORE INTO ids(id) VALUES(?)", (node_id,))
                rowid = self.conn.execute("SELECT rowid FROM ids WHERE id=?", (node_id,)).fetchone()[0]
                self.conn.execute("DELETE FROM vec WHERE rowid=?", (rowid,))
                self.conn.execute("INSERT INTO vec(rowid, embedding) VALUES(?,?)", (rowid, self._blob(vector)))

    def delete(self, node_id: str) -> None:
        with self.conn:
            row = self.conn.execute("SELECT rowid FROM ids WHERE id=?", (node_id,)).fetchone()
            if row:
                self.conn.execute("DELETE FROM vec WHERE rowid=?", (row[0],))
                self.conn.execute("DELETE FROM ids WHERE rowid=?", (row[0],))

    def search(self, vector: list[float], k: int) -> list[tuple[str, float]]:
        if k <= 0 or not any(vector) or self.count() == 0:
            return []
        hits = self.conn.execute("SELECT rowid, distance FROM vec WHERE embedding MATCH ? AND k = ? ORDER BY distance",
                                 (self._blob(vector), int(k))).fetchall()
        marks = ",".join("?" * len(hits))
        names = dict(self.conn.execute(f"SELECT rowid, id FROM ids WHERE rowid IN ({marks})", [h[0] for h in hits]))  # nosec B608: only "?" joined in
        return [(names[r], 1.0 - float(d)) for r, d in hits if r in names]

    def count(self) -> int:
        return self.conn.execute("SELECT COUNT(*) FROM ids").fetchone()[0]

    def ids(self) -> set[str]:
        return {r[0] for r in self.conn.execute("SELECT id FROM ids")}

    def all_vectors(self):
        import numpy as np

        rows = self.conn.execute("SELECT ids.id, vec.embedding FROM ids JOIN vec ON vec.rowid = ids.rowid ORDER BY ids.rowid").fetchall()
        if not rows:
            return [], np.zeros((0, self.dim), dtype=np.float32)
        matrix = np.frombuffer(b"".join(r[1] for r in rows), dtype=np.float32).reshape(len(rows), self.dim)
        return [r[0] for r in rows], matrix.copy()

    def close(self) -> None:
        self.conn.close()
