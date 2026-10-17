"""Project marker: .brain/project.toml (PRD section 5). Reading never creates anything (R1)."""
import hashlib
import subprocess
import tomllib
from pathlib import Path

from brain.errors import UserError
from brain.fsutil import atomic_write, dump_toml
from brain.paths import find_executable

MARKER_DIR = ".brain"
MARKER_FILE = "project.toml"


def marker_in(folder: Path) -> Path:
    return Path(folder) / MARKER_DIR / MARKER_FILE


def find_marker(start: Path) -> Path | None:
    """Nearest marker walking upward from start; the nearest one wins (monorepo)."""
    start = Path(start).resolve()
    for d in (start, *start.parents):
        m = marker_in(d)
        if m.is_file():
            return m
    return None


def read_marker(marker: Path) -> dict:
    try:
        data = tomllib.loads(marker.read_text(encoding="utf-8"))
    except (OSError, tomllib.TOMLDecodeError) as e:
        raise UserError(f"cannot read {marker}: {e}") from e
    if not data.get("id") or not data.get("name"):
        raise UserError(f"{marker} needs id and name")
    return data


def write_marker(folder: Path, project_id: str, name: str) -> Path:
    m = marker_in(folder)
    atomic_write(m, dump_toml({"id": project_id, "name": name}))
    return m


def is_ignored(folder: Path) -> bool:
    return (Path(folder) / MARKER_DIR / "ignore").is_file()


def ensure_gitignore(folder: Path) -> bool:
    """Add .brain/ to .gitignore of a git repo. Returns True if the file changed."""
    folder = Path(folder)
    if not (folder / ".git").exists():
        return False
    gi = folder / ".gitignore"
    text = gi.read_text(encoding="utf-8") if gi.exists() else ""
    if any(line.strip() in (".brain", ".brain/") for line in text.splitlines()):
        return False
    atomic_write(gi, text + ("" if not text or text.endswith("\n") else "\n") + ".brain/\n")
    return True


def remote_hash(folder: Path) -> str | None:
    """Hash of the git origin URL. Advisory only: used to ask a question, never to attach."""
    git = find_executable("git", avoid=[folder])
    if git is None:
        return None
    try:
        r = subprocess.run(
            [git, "-C", str(folder), "remote", "get-url", "origin"],
            capture_output=True, text=True, timeout=5,
        )
    except (OSError, subprocess.SubprocessError):
        return None
    url = r.stdout.strip()
    return hashlib.sha256(url.encode()).hexdigest()[:16] if r.returncode == 0 and url else None
