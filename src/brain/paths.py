import os
import subprocess
import sys
from pathlib import Path

from brain.errors import UserError


def brain_home() -> Path:
    env = os.environ.get("BRAIN_HOME")
    return Path(env) if env else Path.home() / ".brain"


def norm(path) -> str:
    """Canonical string for comparing folder paths."""
    return os.path.normcase(str(Path(path).resolve()))


def is_frozen() -> bool:
    """True when running from a PyInstaller bundle (the desktop app), where `python -m brain` does not exist."""
    return bool(getattr(sys, "frozen", False))


def brain_command() -> list[str]:
    """The command prefix that runs the brain CLI in a child process: the bundled brain.exe, or this Python."""
    if is_frozen():
        exe = Path(sys.executable).parent / ("brain.exe" if os.name == "nt" else "brain")
        if not exe.is_file():
            raise UserError(f"brain.exe was not found next to {sys.executable}; reinstall Project Brain")
        return [str(exe)]
    return [sys.executable, "-m", "brain"]


def find_executable(name: str, avoid=()) -> str | None:
    """Resolve a program from the system PATH only.

    Brain runs inside folders other people wrote, and on Windows a bare program name can resolve to a file in the
    current folder. So the current folder, any folder in `avoid`, anything inside them, and relative PATH entries
    are never searched.
    """
    banned = {os.path.normcase(os.path.realpath(p)) for p in (os.getcwd(), *avoid)}
    exts = [""] if os.name != "nt" else os.environ.get("PATHEXT", ".COM;.EXE;.BAT;.CMD").lower().split(";")
    for entry in os.environ.get("PATH", "").split(os.pathsep):
        if not entry or not os.path.isabs(entry):
            continue
        real = os.path.normcase(os.path.realpath(entry))
        if any(real == b or real.startswith(b + os.sep) for b in banned):
            continue
        for ext in exts:
            candidate = os.path.join(entry, name + ext)
            if os.path.isfile(candidate) and os.access(candidate, os.X_OK):
                return candidate
    return None


def secure_dir(path: Path) -> None:
    """Create a directory readable by the owner only (PRD section 12)."""
    path.mkdir(parents=True, exist_ok=True)
    if sys.platform == "win32":
        user = os.environ.get("USERNAME")
        icacls = os.path.join(os.environ.get("SystemRoot", r"C:\Windows"), "System32", "icacls.exe")
        if user and os.path.isfile(icacls):
            subprocess.run(
                [icacls, str(path), "/inheritance:r", "/grant:r", f"{user}:(OI)(CI)F"],
                capture_output=True, check=False,
            )
    else:
        path.chmod(0o700)
