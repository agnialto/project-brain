"""Adopt mode: pull short typed lines out of notes the user points to. Heuristic (no model), so everything
is `inferred` until approved. Only the matching line is kept; chat transcripts are never stored (R7)."""
import re
from pathlib import Path

from brain.draft import clip, title_of
from brain.errors import UserError
from brain.models import Edge, Node, new_id

MAX_PER_FILE = 40
MAX_LINE = 200
MAX_BYTES = 500_000
CHAT_PREFIX = re.compile(r"^\s*(user|assistant|human|ai|claude|you|me|system)\s*:", re.I)
_RULES = [
    ("Decision", re.compile(r"^(?:decision|decided|we decided|we chose|chose)\b[:\s,-]*(.+)", re.I)),
    ("Failure", re.compile(r"^(?:failed|failure|didn'?t work|did not work|broke|broken|bug)\b[:\s,-]*(.+)", re.I)),
    ("Task", re.compile(r"^(?:todo|to do|next)\b[:\s,-]*(.+)", re.I)),
    ("Constraint", re.compile(r"^((?:we |you |please )?(?:never|must not|do not|don'?t|always|rule)\b.+)", re.I)),
]


def extract(paths: list[str]) -> list[tuple[Node, list[Edge]]]:
    out: list[tuple[Node, list[Edge]]] = []
    for raw in paths:
        path = Path(raw)
        if not path.is_file() or path.suffix.lower() not in (".md", ".txt", ".rst"):
            raise UserError(f"--adopt reads .md, .txt or .rst notes; cannot use {raw}")
        if path.stat().st_size > MAX_BYTES:
            raise UserError(f"{raw} is larger than {MAX_BYTES // 1000} KB")
        seen: set[str] = set()
        count = 0
        for line in path.read_text(encoding="utf-8", errors="ignore").splitlines():
            line = re.sub(r"^[\s>*\-#\d.)]+", "", line).strip()
            if not line or len(line) > MAX_LINE or CHAT_PREFIX.match(line):
                continue
            for type_, rx in _RULES:
                m = rx.match(line)
                if not m or line.lower() in seen:
                    continue
                seen.add(line.lower())
                text = m.group(1).strip()
                extra = {"Decision": {"choice": clip(text, 120)}, "Failure": {"tried": clip(text, 120), "severity": "medium"},
                         "Task": {"state": "todo"}, "Constraint": {"rule": clip(text, 200), "scope": "project"}}[type_]
                out.append((Node(id=new_id(type_), type=type_, title=title_of(text), summary=clip(line), status="inferred",
                                 source_refs=[{"path": str(path)}], extra=extra), []))
                count += 1
                break
            if count >= MAX_PER_FILE:
                break
    return out
