"""Registry: which projects exist and where (advisory, PRD section 5). One SQLite file."""
from __future__ import annotations  # this class has a method named `list`, which a later `-> list[dict]` would pick up

import sqlite3
from pathlib import Path

from brain.models import now_iso
from brain.paths import norm, secure_dir

SCHEMA = """
CREATE TABLE IF NOT EXISTS projects(
  id TEXT PRIMARY KEY, name TEXT UNIQUE NOT NULL, state TEXT NOT NULL,
  remote_hash TEXT, created_at TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS project_paths(
  project_id TEXT NOT NULL, path TEXT NOT NULL, PRIMARY KEY(project_id, path));
CREATE TABLE IF NOT EXISTS tombstones(id TEXT, name TEXT, forgotten_at TEXT);
"""


class Registry:
    def __init__(self, conn: sqlite3.Connection):
        self.conn = conn

    @classmethod
    def open(cls, home: Path, create: bool = False) -> "Registry | None":
        """Without create=True a missing registry returns None and nothing is written (R1)."""
        db = Path(home) / "registry.db"
        if not db.exists():
            if not create:
                return None
            secure_dir(Path(home))
        conn = sqlite3.connect(db, timeout=15)
        conn.row_factory = sqlite3.Row
        conn.executescript(SCHEMA)
        return cls(conn)

    def close(self) -> None:
        self.conn.close()

    def add_project(self, pid: str, name: str, state: str, path, remote_hash: str | None) -> None:
        with self.conn:
            self.conn.execute(
                "INSERT INTO projects(id,name,state,remote_hash,created_at) VALUES(?,?,?,?,?)",
                (pid, name, state, remote_hash, now_iso()),
            )
            self.conn.execute("INSERT OR IGNORE INTO project_paths VALUES(?,?)", (pid, norm(path)))

    def add_path(self, pid: str, path) -> None:
        with self.conn:
            self.conn.execute("INSERT OR IGNORE INTO project_paths VALUES(?,?)", (pid, norm(path)))

    def set_state(self, pid: str, state: str) -> None:
        with self.conn:
            self.conn.execute("UPDATE projects SET state=? WHERE id=?", (state, pid))

    def get(self, ident: str) -> dict | None:
        """Look up by id or by name."""
        row = self.conn.execute("SELECT * FROM projects WHERE id=? OR name=?", (ident, ident)).fetchone()
        return self._with_paths(row) if row else None

    def name_taken(self, name: str) -> bool:
        return self.conn.execute("SELECT 1 FROM projects WHERE name=?", (name,)).fetchone() is not None

    def list(self) -> list[dict]:
        rows = self.conn.execute("SELECT * FROM projects ORDER BY name").fetchall()
        return [self._with_paths(r) for r in rows]

    def find_candidates(self, path, remote_hash: str | None) -> list[dict]:
        """Projects that share this folder or git remote. Used only to ask the user."""
        p = norm(path)
        found = {}
        for r in self.conn.execute("SELECT project_id FROM project_paths WHERE path=?", (p,)):
            found[r[0]] = None
        if remote_hash:
            for r in self.conn.execute("SELECT id FROM projects WHERE remote_hash=?", (remote_hash,)):
                found[r[0]] = None
        return [self.get(pid) for pid in found]

    def remove(self, pid: str) -> None:
        row = self.get(pid)
        with self.conn:
            if row:
                self.conn.execute("INSERT INTO tombstones VALUES(?,?,?)", (row["id"], row["name"], now_iso()))
            self.conn.execute("DELETE FROM project_paths WHERE project_id=?", (pid,))
            self.conn.execute("DELETE FROM projects WHERE id=?", (pid,))

    def _with_paths(self, row) -> dict:
        d = dict(row)
        d["paths"] = [r[0] for r in self.conn.execute("SELECT path FROM project_paths WHERE project_id=?", (d["id"],))]
        return d
