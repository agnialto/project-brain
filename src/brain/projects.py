"""Creating and linking projects: the logic shared by `brain init` and the desktop app.

Only a human reaches these functions (the CLI or the app's Add-project wizard); no MCP tool does (R2).
`inspect` looks without writing anything, so asking "is this folder tracked?" never creates a file (R1).
"""
from dataclasses import dataclass, field
from pathlib import Path

from brain.errors import UserError
from brain.marker import (ensure_gitignore, is_ignored, marker_in, read_marker, remote_hash,
                          write_marker)
from brain.paths import brain_home, norm
from brain.project import Project
from brain.registry import Registry


@dataclass
class FolderCheck:
    folder: Path
    name: str                                   # a suggested project name: the folder's name
    same_marker: dict | None = None             # a folder that carries another project's marker (a copy)
    candidates: list = field(default_factory=list)   # registry rows sharing this folder's path or git remote
    ignored: bool = False                       # the folder was marked `brain ignore`

    @property
    def needs_choice(self) -> bool:
        """Brain never guesses (R6): any match means the human must say link or new."""
        return self.same_marker is not None or bool(self.candidates)

    @property
    def rows(self) -> list:
        return [self.same_marker] if self.same_marker else list(self.candidates)


def inspect(folder, home: Path | None = None) -> FolderCheck:
    folder = Path(folder).resolve()
    reg = Registry.open(home or brain_home())  # None when no registry exists: nothing is created
    try:
        check = FolderCheck(folder, folder.name, ignored=is_ignored(folder))
        if marker_in(folder).is_file():
            data = read_marker(marker_in(folder))
            row = reg.get(data["id"]) if reg else None
            if row is None:
                raise UserError(f"marker points at unknown project {data['id']}; restore its store or delete .brain/project.toml")
            if norm(folder) in row["paths"]:
                raise UserError(f"this folder is already tracked as {row['name']!r}")
            check.same_marker = row
        elif reg is not None:
            check.candidates = reg.find_candidates(folder, remote_hash(folder))
        return check
    finally:
        if reg is not None:
            reg.close()


def create(folder, name: str, home: Path | None = None, mode: str = "confirm") -> Project:
    """A new project in the onboarding state. The caller continues with the scan and the interview."""
    folder, home = Path(folder).resolve(), home or brain_home()
    if is_ignored(folder):  # creating on purpose overrides an earlier "never track this"
        (folder / ".brain" / "ignore").unlink()
    reg = Registry.open(home, create=True)
    try:
        return Project.create(home, reg, name, folder, mode)
    finally:
        reg.close()


def link(folder, row: dict, home: Path | None = None) -> None:
    """Point this folder at an existing project (a moved or copied folder the human says is the same project)."""
    folder = Path(folder).resolve()
    reg = Registry.open(home or brain_home())
    if reg is None:
        raise UserError("no registry to link into")
    try:
        write_marker(folder, row["id"], row["name"])
        reg.add_path(row["id"], folder)
        ensure_gitignore(folder)
    finally:
        reg.close()
