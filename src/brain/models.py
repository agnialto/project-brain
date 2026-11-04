"""Typed nodes and edges (PRD section 4). Only structured records exist (R7)."""
import re
import secrets
from dataclasses import dataclass, field
from datetime import datetime, timezone

from brain.errors import ValidationError

NODE_TYPES = ("Project", "Component", "Decision", "Failure", "Constraint", "Task", "Session")
EDGE_TYPES = (
    "PART_OF", "DEPENDS_ON", "TOUCHES", "DECIDED_BECAUSE", "CAUSED_BY",
    "FIXED_BY", "SUPERSEDES", "BLOCKS", "RELATES_TO",
)
STATUSES = ("scanned", "inferred", "confirmed")
SOURCE_TOOLS = ("claude-code", "cursor", "antigravity", "claude-app", "chat", "cli")
TASK_STATES = ("todo", "doing", "blocked", "done")
SEVERITIES = ("low", "medium", "high", "critical")  # PRD names severity but not its scale

TYPE_DIR = {t: t.lower() for t in NODE_TYPES}
ID_PREFIX = {
    "Project": "proj", "Component": "comp", "Decision": "dec", "Failure": "fail",
    "Constraint": "con", "Task": "task", "Session": "sess",
}
# Type-specific fields allowed in Node.extra. Anything else is rejected, so free-form text cannot sneak in.
TYPE_FIELDS = {
    "Project": {"goal", "stack"},
    "Component": {"paths", "owner_notes", "kind"},
    "Decision": {"choice", "alternatives", "reason"},
    "Failure": {"tried", "symptom", "root_cause", "fix", "severity"},
    "Constraint": {"rule", "scope"},
    "Task": {"state", "next_step"},
    "Session": {"done", "in_progress", "next_step", "gotchas"},
}
REF_KEYS = {"path", "commit", "lines"}
ID_RE = re.compile(r"^[a-z]+_\d{4}-\d{2}-\d{2}_[0-9a-f]{4,}$")
MAX_TITLE_WORDS = 12
MAX_SUMMARY_CHARS = 300


_ISSUED: set[str] = set()


def now_iso() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def new_id(node_type: str) -> str:
    if node_type not in NODE_TYPES:
        raise ValidationError(f"unknown node type: {node_type}")
    date = datetime.now(timezone.utc).strftime("%Y-%m-%d")
    # 8 hex characters (4.3 billion per type per day). The earlier 4 collided in every bulk import of a few thousand notes
    # by the birthday effect, so ids a process has already issued are also never reused by that process.
    while True:
        candidate = f"{ID_PREFIX[node_type]}_{date}_{secrets.token_hex(4)}"
        if candidate not in _ISSUED:
            _ISSUED.add(candidate)
            return candidate


@dataclass
class Node:
    id: str
    type: str
    title: str
    summary: str
    status: str
    body: str = ""
    created_at: str = field(default_factory=now_iso)
    valid_from: str = field(default_factory=now_iso)
    valid_until: str | None = None
    superseded_by: str | None = None
    source_tool: str = "cli"
    source_refs: list = field(default_factory=list)
    cluster_id: str | None = None
    importance: float = 0.5
    last_accessed: str | None = None
    access_count: int = 0
    extra: dict = field(default_factory=dict)

    def validate(self) -> "Node":
        def bad(msg):
            raise ValidationError(f"{self.id or '<new>'}: {msg}")

        if self.type not in NODE_TYPES:
            bad(f"unknown type {self.type!r}")
        if not ID_RE.match(self.id or ""):
            bad("malformed id")
        if self.status not in STATUSES:
            bad(f"status must be one of {STATUSES}")
        if not self.title.strip() or len(self.title.split()) > MAX_TITLE_WORDS:
            bad(f"title must be 1-{MAX_TITLE_WORDS} words")
        if not self.summary.strip() or len(self.summary) > MAX_SUMMARY_CHARS:
            bad(f"summary must be 1-{MAX_SUMMARY_CHARS} characters")
        if self.source_tool not in SOURCE_TOOLS:
            bad(f"source_tool must be one of {SOURCE_TOOLS}")
        if not 0.0 <= self.importance <= 1.0:
            bad("importance must be between 0 and 1")
        unknown = set(self.extra) - TYPE_FIELDS[self.type]
        if unknown:
            bad(f"fields not allowed on {self.type}: {sorted(unknown)}")
        for ref in self.source_refs:
            if not isinstance(ref, dict) or not isinstance(ref.get("path"), str) or set(ref) - REF_KEYS:
                bad(f"source_refs entries are pointers only, keys {sorted(REF_KEYS)}")
        if self.type == "Task" and self.extra.get("state", "todo") not in TASK_STATES:
            bad(f"task state must be one of {TASK_STATES}")
        if self.type == "Failure" and self.extra.get("severity", "medium") not in SEVERITIES:
            bad(f"severity must be one of {SEVERITIES}")
        self.title, self.summary, self.body = self.title.strip(), self.summary.strip(), self.body.strip()
        return self

    def to_dict(self) -> dict:
        return {
            "id": self.id, "type": self.type, "title": self.title, "summary": self.summary,
            "status": self.status, "body": self.body, "created_at": self.created_at,
            "valid_from": self.valid_from, "valid_until": self.valid_until,
            "superseded_by": self.superseded_by, "source_tool": self.source_tool,
            "source_refs": self.source_refs, "cluster_id": self.cluster_id,
            "importance": self.importance, "last_accessed": self.last_accessed,
            "access_count": self.access_count, "extra": self.extra,
        }

    @classmethod
    def from_dict(cls, d: dict) -> "Node":
        unknown = set(d) - {f for f in cls.__dataclass_fields__}
        if unknown:
            raise ValidationError(f"unknown node fields: {sorted(unknown)}")
        try:
            return cls(**d)
        except TypeError as e:
            raise ValidationError(str(e)) from e

    @property
    def is_current(self) -> bool:
        return self.valid_until is None


@dataclass
class Edge:
    src: str
    dst: str
    type: str
    weight: float = 1.0

    def validate(self) -> "Edge":
        if self.type not in EDGE_TYPES:
            raise ValidationError(f"unknown edge type {self.type!r}")
        if not self.src or not self.dst or self.src == self.dst:
            raise ValidationError("edge needs two distinct node ids")
        return self
