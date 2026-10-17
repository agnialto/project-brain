"""Per-project activity log: what happened and when, never what it was about (PRD section 12, Logging).

Fields are reduced to numbers, booleans and short id-like tokens. A title, a summary or any text from a user file
cannot get in, because a value that is not a safe token is written as "-". Rotated at 5 MB.
"""
import os
import re
from datetime import datetime, timezone

ROTATE_BYTES = 5 * 1024 * 1024
_TOKEN = re.compile(r"^[A-Za-z0-9_.:\-]{1,80}$")


def _value(v) -> str:
    if isinstance(v, bool):
        return "true" if v else "false"
    if isinstance(v, (int, float)):
        return str(v)
    return v if isinstance(v, str) and _TOKEN.match(v) else "-"


def log(project, event: str, **fields) -> None:
    """Append one line. Logging must never break the thing being logged, so every failure is swallowed."""
    try:
        path = project.dir / "activity.log"
        if path.is_file() and path.stat().st_size > ROTATE_BYTES:
            os.replace(path, path.with_name("activity.log.1"))
        stamp = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
        parts = " ".join(f"{k}={_value(v)}" for k, v in fields.items() if v is not None)
        with open(path, "a", encoding="utf-8", newline="\n") as f:
            f.write(f"{stamp} {_value(event)} {parts}".rstrip() + "\n")
    except (OSError, AttributeError):
        pass
