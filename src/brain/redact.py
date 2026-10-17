"""Secret redaction, run before every write (PRD section 12)."""
import re

from brain.errors import SecretRejected
from brain.models import Node

MASK = "[redacted]"
MOSTLY_SECRET = 0.5

_PATTERNS = [
    re.compile(r"-----BEGIN [A-Z ]*PRIVATE KEY-----.*?(?:-----END [A-Z ]*PRIVATE KEY-----|$)", re.S),
    re.compile(r"\bAKIA[0-9A-Z]{16}\b"),
    re.compile(r"\bgh[pousr]_[A-Za-z0-9]{20,}\b"),
    re.compile(r"\bgithub_pat_[A-Za-z0-9_]{20,}\b"),
    re.compile(r"\bsk-[A-Za-z0-9_\-]{16,}"),
    re.compile(r"\bxox[baprs]-[A-Za-z0-9\-]{10,}"),
    re.compile(r"\beyJ[A-Za-z0-9_\-]{8,}\.[A-Za-z0-9_\-]{8,}\.[A-Za-z0-9_\-]{8,}"),
    re.compile(r"\bAIza[0-9A-Za-z_\-]{35}\b"),
]
_KEY_VALUE = re.compile(
    r"(?i)\b(password|passwd|pwd|secret|token|api[_-]?key|access[_-]?key)\b(\s*[:=]\s*)(['\"]?)([^\s'\",;]{4,})\3"
)
_URL_CREDS = re.compile(r"(://[^/\s:@]+:)([^@\s/]+)(@)")


def redact(text: str) -> tuple[str, int]:
    """Return (clean_text, number_of_characters_masked)."""
    removed = 0

    def mask(m: re.Match) -> str:
        nonlocal removed
        removed += len(m.group(0))
        return MASK

    for pat in _PATTERNS:
        text = pat.sub(mask, text)

    def kv(m: re.Match) -> str:
        nonlocal removed
        if m.group(4) == MASK:
            return m.group(0)
        removed += len(m.group(4))
        return f"{m.group(1)}{m.group(2)}{m.group(3)}{MASK}{m.group(3)}"

    text = _KEY_VALUE.sub(kv, text)

    def url(m: re.Match) -> str:
        nonlocal removed
        removed += len(m.group(2))
        return f"{m.group(1)}{MASK}{m.group(3)}"

    return _URL_CREDS.sub(url, text), removed


def _walk(value):
    """Redact every string inside str/list/dict. Returns (new_value, removed, total_chars)."""
    if isinstance(value, str):
        clean, removed = redact(value)
        return clean, removed, len(value)
    if isinstance(value, list):
        out, r, t = [], 0, 0
        for v in value:
            nv, rr, tt = _walk(v)
            out.append(nv)
            r, t = r + rr, t + tt
        return out, r, t
    if isinstance(value, dict):
        out, r, t = {}, 0, 0
        for k, v in value.items():
            nv, rr, tt = _walk(v)
            out[k] = nv
            r, t = r + rr, t + tt
        return out, r, t
    return value, 0, 0


def redact_node(node: Node) -> Node:
    """Redact text fields in place. Raises SecretRejected if the note is mostly secret."""
    removed = total = 0
    for attr in ("title", "summary", "body"):
        clean, r, t = _walk(getattr(node, attr))
        setattr(node, attr, clean)
        removed, total = removed + r, total + t
    node.extra, r, t = _walk(node.extra)
    removed, total = removed + r, total + t
    if total and removed / total > MOSTLY_SECRET:
        raise SecretRejected("note is mostly secret material and was not stored")
    return node
