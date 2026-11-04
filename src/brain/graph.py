"""GraphStore interface and its SQLite backend (PRD section 3 fallback).

The PRD prefers LadybugDB; it has no wheel for Python 3.15 yet, so SQLite sits behind
the same interface and Ladybug can be added later without touching callers.
"""
import json
import sqlite3
from abc import ABC, abstractmethod
from pathlib import Path

from brain.models import Edge, Node

SCHEMA = """
CREATE TABLE IF NOT EXISTS nodes(
  id TEXT PRIMARY KEY, type TEXT NOT NULL, title TEXT NOT NULL, summary TEXT NOT NULL,
  body TEXT NOT NULL, status TEXT NOT NULL, created_at TEXT, valid_from TEXT, valid_until TEXT,
  superseded_by TEXT, source_tool TEXT, cluster_id TEXT, importance REAL, last_accessed TEXT,
  access_count INTEGER, source_refs TEXT, extra TEXT);
CREATE TABLE IF NOT EXISTS edges(
  src TEXT NOT NULL, dst TEXT NOT NULL, type TEXT NOT NULL, weight REAL NOT NULL,
  PRIMARY KEY(src, dst, type));
CREATE INDEX IF NOT EXISTS edges_dst ON edges(dst);
CREATE INDEX IF NOT EXISTS nodes_type ON nodes(type);
"""
_COLS = ["id", "type", "title", "summary", "body", "status", "created_at", "valid_from", "valid_until",
         "superseded_by", "source_tool", "cluster_id", "importance", "last_accessed", "access_count"]


def copy_database(src: Path, dst: Path) -> None:
    """A consistent copy of a SQLite file that another process may be writing (SQLite's own backup call)."""
    source = sqlite3.connect(f"file:{Path(src).as_posix()}?mode=ro", uri=True, timeout=15)
    try:
        target = sqlite3.connect(dst)
        try:
            source.backup(target)
        finally:
            target.close()
    finally:
        source.close()


class GraphStore(ABC):
    @abstractmethod
    def put_node(self, node: Node) -> None: ...
    @abstractmethod
    def get_node(self, node_id: str) -> Node | None: ...
    @abstractmethod
    def put_nodes(self, nodes: list[Node]) -> None: ...
    @abstractmethod
    def put_edges(self, edges: list[Edge]) -> None: ...
    @abstractmethod
    def delete_node(self, node_id: str) -> None: ...
    @abstractmethod
    def put_edge(self, edge: Edge) -> None: ...
    @abstractmethod
    def edges_from(self, node_id: str, limit: int = -1) -> list[Edge]: ...
    @abstractmethod
    def edges_to(self, node_id: str, limit: int = -1) -> list[Edge]: ...
    @abstractmethod
    def clear(self) -> None:
        """Remove every node and edge in place. Never deletes the file, so other open connections keep working."""
    @abstractmethod
    def current_ids(self) -> set[str]: ...
    @abstractmethod
    def all_edges(self) -> list[Edge]: ...
    @abstractmethod
    def touches_map(self) -> dict[str, set[str]]:
        """Every TOUCHES edge as {source id: {target ids}}, in one query."""
    @abstractmethod
    def ids_touching(self, target_ids: list[str]) -> set[str]:
        """Sources that have a TOUCHES edge to any of these targets."""
    @abstractmethod
    def ids_by_ref_path(self, paths: list[str]) -> set[str]:
        """Nodes whose source_refs contain exactly one of these paths."""
    @abstractmethod
    def list_nodes(self, types=None, statuses=None, include_history: bool = False, limit: int = -1) -> list[Node]: ...
    @abstractmethod
    def counts(self) -> dict: ...
    @abstractmethod
    def close(self) -> None: ...


class SqliteGraphStore(GraphStore):
    def __init__(self, path: Path):
        # The MCP server runs sync tools on worker threads; calls are serialized by the server's lock.
        self.conn = sqlite3.connect(path, check_same_thread=False, timeout=15)  # wait for another process, don't fail
        self.conn.row_factory = sqlite3.Row
        self.conn.executescript(SCHEMA)

    _INSERT = f"INSERT OR REPLACE INTO nodes({','.join(_COLS)},source_refs,extra) VALUES({','.join('?' * (len(_COLS) + 2))})"

    @staticmethod
    def _row(n: Node) -> list:
        return [getattr(n, c) for c in _COLS] + [json.dumps(n.source_refs), json.dumps(n.extra)]

    def put_node(self, n: Node) -> None:
        self.put_nodes([n])

    def put_nodes(self, nodes: list[Node]) -> None:
        with self.conn:  # one transaction for the whole batch
            self.conn.executemany(self._INSERT, [self._row(n) for n in nodes])

    def put_edges(self, edges: list[Edge]) -> None:
        with self.conn:
            self.conn.executemany(
                "INSERT OR REPLACE INTO edges VALUES(?,?,?,?)", [(e.src, e.dst, e.type, e.weight) for e in edges]
            )

    def get_node(self, node_id: str) -> Node | None:
        row = self.conn.execute("SELECT * FROM nodes WHERE id=?", (node_id,)).fetchone()
        return self._node(row) if row else None

    def delete_node(self, node_id: str) -> None:
        with self.conn:
            self.conn.execute("DELETE FROM edges WHERE src=? OR dst=?", (node_id, node_id))
            self.conn.execute("DELETE FROM nodes WHERE id=?", (node_id,))

    def put_edge(self, e: Edge) -> None:
        self.put_edges([e])

    def edges_from(self, node_id: str, limit: int = -1) -> list[Edge]:
        rows = self.conn.execute("SELECT * FROM edges WHERE src=? ORDER BY type,dst LIMIT ?", (node_id, limit))
        return [Edge(**dict(r)) for r in rows]

    def edges_to(self, node_id: str, limit: int = -1) -> list[Edge]:
        rows = self.conn.execute("SELECT * FROM edges WHERE dst=? ORDER BY type,src LIMIT ?", (node_id, limit))
        return [Edge(**dict(r)) for r in rows]

    def clear(self) -> None:
        with self.conn:
            self.conn.execute("DELETE FROM edges")
            self.conn.execute("DELETE FROM nodes")

    def current_ids(self) -> set[str]:
        return {r[0] for r in self.conn.execute("SELECT id FROM nodes WHERE valid_until IS NULL")}

    def all_edges(self) -> list[Edge]:
        return [Edge(**dict(r)) for r in self.conn.execute("SELECT * FROM edges")]

    def touches_map(self) -> dict[str, set[str]]:
        out: dict[str, set[str]] = {}
        for src, dst in self.conn.execute("SELECT src, dst FROM edges WHERE type='TOUCHES'"):
            out.setdefault(src, set()).add(dst)
        return out

    def ids_touching(self, target_ids: list[str]) -> set[str]:
        found: set[str] = set()
        for i in range(0, len(target_ids), 500):
            chunk = target_ids[i:i + 500]
            marks = ",".join("?" * len(chunk))
            found |= {r[0] for r in self.conn.execute(
                f"SELECT src FROM edges WHERE type='TOUCHES' AND dst IN ({marks})", chunk)}  # nosec B608: only "?" joined in
        return found

    def ids_by_ref_path(self, paths: list[str]) -> set[str]:
        found: set[str] = set()
        for p in paths:
            needle = f'"path": {json.dumps(p)}'  # matches the exact string, quotes included
            found |= {r[0] for r in self.conn.execute("SELECT id FROM nodes WHERE instr(source_refs, ?) > 0", (needle,))}
        return found

    def list_nodes(self, types=None, statuses=None, include_history: bool = False, limit: int = -1) -> list[Node]:
        where, args = [], []
        if not include_history:
            where.append("valid_until IS NULL")
        for col, vals in (("type", types), ("status", statuses)):
            if vals:
                where.append(f"{col} IN ({','.join('?' * len(vals))})")
                args += list(vals)
        # `where` holds fixed column names with "?" placeholders; every value travels as a bound parameter
        sql = ("SELECT * FROM nodes" + (" WHERE " + " AND ".join(where) if where else "")  # nosec B608
               + " ORDER BY created_at, id LIMIT ?")
        return [self._node(r) for r in self.conn.execute(sql, [*args, limit])]

    def counts(self) -> dict:
        q = self.conn.execute
        return {
            "nodes": q("SELECT COUNT(*) FROM nodes").fetchone()[0],
            "edges": q("SELECT COUNT(*) FROM edges").fetchone()[0],
            "superseded": q("SELECT COUNT(*) FROM nodes WHERE valid_until IS NOT NULL").fetchone()[0],
        }

    def close(self) -> None:
        self.conn.close()

    @staticmethod
    def _node(row) -> Node:
        d = dict(row)
        d["source_refs"] = json.loads(d["source_refs"])
        d["extra"] = json.loads(d["extra"])
        return Node(**d)
