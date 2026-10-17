import os
import time
from pathlib import Path


def atomic_write(path: Path, text: str) -> None:
    """Write via a temp file in the same folder, then rename. A killed process never leaves a torn file."""
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".tmp")
    with open(tmp, "w", encoding="utf-8", newline="\n") as f:
        f.write(text)
        f.flush()
        os.fsync(f.fileno())
    for attempt in range(5):  # Windows: an indexer or virus scanner may hold the target for a moment
        try:
            os.replace(tmp, path)
            return
        except PermissionError:
            if attempt == 4:
                tmp.unlink(missing_ok=True)
                raise
            time.sleep(0.05 * (attempt + 1))


def _val(x) -> str:
    import json

    if isinstance(x, bool):
        return "true" if x else "false"
    if isinstance(x, (int, float)):
        return repr(x)
    if isinstance(x, (list, tuple)):
        return "[" + ", ".join(_val(i) for i in x) + "]"
    return json.dumps(str(x))  # JSON escapes are valid in TOML basic strings


def dump_toml(data: dict) -> str:
    """Minimal TOML writer: scalars and lists at top level, one level of tables."""
    lines = [f"{k} = {_val(v)}" for k, v in data.items() if not isinstance(v, dict)]
    for k, table in data.items():
        if isinstance(table, dict):
            lines += ["", f"[{k}]"] + [f"{kk} = {_val(vv)}" for kk, vv in table.items()]
    return "\n".join(lines) + "\n"
