"""Weekly local backups of everything Brain stores, and restoring from them.

A backup is one zip in <BRAIN_HOME>/backups: the registry, every project's store (SQLite files copied with SQLite's own
backup call so a running server cannot leave a torn copy), and a manifest. Nothing leaves this computer (R5).
Restoring never overwrites a project unless asked, and replacing one first backs up what is there.
"""
import json
import shutil
import tempfile
import zipfile
from datetime import datetime, timedelta, timezone
from pathlib import Path

from brain.errors import UserError
from brain.graph import copy_database
from brain.paths import brain_home, secure_dir
from brain.registry import Registry

DIR = "backups"
PREFIX = "brain-backup-"
INTERVAL = timedelta(days=7)
KEEP = 8
SQLITE_SUFFIXES = (".sqlite", ".db")
VERSION = 1


def backups_dir(home: Path | None = None) -> Path:
    return Path(home or brain_home()) / DIR


def _stamp(now: datetime) -> str:
    return now.strftime("%Y%m%d-%H%M%S")


def create(home: Path | None = None, now: datetime | None = None, reason: str = "weekly") -> Path:
    home = Path(home or brain_home())
    now = now or datetime.now(timezone.utc)
    if not (home / "registry.db").is_file():
        raise UserError("nothing to back up yet: no project has been created")
    out_dir = backups_dir(home)
    secure_dir(out_dir)
    target = out_dir / f"{PREFIX}{_stamp(now)}.zip"
    n = 1
    while target.exists():  # two backups in the same second
        n += 1
        target = out_dir / f"{PREFIX}{_stamp(now)}-{n}.zip"
    part = target.with_suffix(".part")
    reg = Registry.open(home)
    try:
        rows = {r["id"]: r for r in reg.list()} if reg else {}
    finally:
        if reg:
            reg.close()
    projects = []
    with tempfile.TemporaryDirectory(prefix="brain_backup_") as tmp, zipfile.ZipFile(part, "w", zipfile.ZIP_DEFLATED) as z:
        tmp = Path(tmp)
        copy_database(home / "registry.db", tmp / "registry.db")
        z.write(tmp / "registry.db", "registry.db")
        pdirs = sorted((home / "projects").glob("*")) if (home / "projects").is_dir() else []
        for pdir in pdirs:
            if not pdir.is_dir():
                continue
            files = 0
            for f in sorted(pdir.rglob("*")):
                if not f.is_file() or f.name.endswith(("-wal", "-shm", ".lock")):
                    continue
                arc = f"projects/{pdir.name}/{f.relative_to(pdir).as_posix()}"
                if f.suffix in SQLITE_SUFFIXES:
                    copy = tmp / f"{pdir.name}-{f.name}"
                    copy_database(f, copy)
                    z.write(copy, arc)
                    copy.unlink()
                else:
                    z.write(f, arc)
                files += 1
            projects.append({"id": pdir.name, "name": rows.get(pdir.name, {}).get("name", pdir.name), "files": files})
        z.writestr("manifest.json", json.dumps({"version": VERSION, "created": now.isoformat(), "reason": reason,
                                                 "projects": projects}, indent=2))
    part.replace(target)
    prune(home)
    return target


def _manifest(archive: Path) -> dict:
    try:
        with zipfile.ZipFile(archive) as z:
            return json.loads(z.read("manifest.json"))
    except (OSError, KeyError, ValueError, zipfile.BadZipFile) as e:
        raise UserError(f"{Path(archive).name} is not a Brain backup ({type(e).__name__})") from e


def list_backups(home: Path | None = None) -> list[dict]:
    """Newest first. A damaged file is listed with ok=False rather than hidden."""
    out = []
    for p in sorted(backups_dir(home).glob(f"{PREFIX}*.zip"), reverse=True):
        item = {"name": p.name, "path": str(p), "size": p.stat().st_size, "ok": True, "projects": [], "created": None}
        try:
            m = _manifest(p)
            item.update(created=m.get("created"), projects=m.get("projects", []), reason=m.get("reason"))
        except UserError as e:
            item.update(ok=False, error=str(e))
        out.append(item)
    return out


def latest_time(home: Path | None = None) -> datetime | None:
    for b in list_backups(home):
        if b["ok"] and b["created"]:
            return datetime.fromisoformat(b["created"])
    return None


def is_due(home: Path | None = None, now: datetime | None = None) -> bool:
    home = Path(home or brain_home())
    if not (home / "registry.db").is_file():
        return False  # nothing is tracked yet
    last = latest_time(home)
    return last is None or (now or datetime.now(timezone.utc)) - last >= INTERVAL


def run_if_due(home: Path | None = None, now: datetime | None = None) -> Path | None:
    return create(home, now) if is_due(home, now) else None


def prune(home: Path | None = None, keep: int = KEEP) -> list[str]:
    removed = []
    for b in list_backups(home)[keep:]:
        Path(b["path"]).unlink(missing_ok=True)
        removed.append(b["name"])
    return removed


def _safe_members(z: zipfile.ZipFile) -> None:
    for name in z.namelist():
        parts = Path(name).parts
        if name.startswith(("/", "\\")) or ".." in parts or (parts and ":" in parts[0]):
            raise UserError(f"unsafe path in backup: {name}")


def resolve(archive: str | Path, home: Path | None = None) -> Path:
    """A path, the name of a file in the backups folder, or 'latest'."""
    if str(archive) == "latest":
        found = [b for b in list_backups(home) if b["ok"]]
        if not found:
            raise UserError("there are no backups yet")
        return Path(found[0]["path"])
    p = Path(archive)
    if not p.is_file():
        p = backups_dir(home) / str(archive)
    if not p.is_file():
        raise UserError(f"no backup named {archive}")
    return p


def restore(archive: str | Path, home: Path | None = None, project_ids: list[str] | None = None,
            replace: bool = False) -> dict:
    home = Path(home or brain_home())
    archive = resolve(archive, home)
    manifest = _manifest(archive)
    wanted = {p["id"] for p in manifest["projects"]}
    if project_ids:
        unknown = set(project_ids) - wanted
        if unknown:
            raise UserError(f"not in this backup: {', '.join(sorted(unknown))}")
        wanted = set(project_ids)
    result = {"restored": [], "skipped": [], "replaced": [], "safety_backup": None}
    secure_dir(home)
    with tempfile.TemporaryDirectory(prefix="brain_restore_") as tmp, zipfile.ZipFile(archive) as z:
        tmp = Path(tmp)
        _safe_members(z)
        z.extractall(tmp)
        old_reg = Registry.open(tmp)
        live = Registry.open(home, create=True)
        try:
            for pid in sorted(wanted):
                src, dst = tmp / "projects" / pid, home / "projects" / pid
                if dst.exists():
                    if not replace:
                        result["skipped"].append(pid)
                        continue
                    if result["safety_backup"] is None:
                        result["safety_backup"] = create(home, reason="before-restore").name
                    shutil.rmtree(dst)
                    result["replaced"].append(pid)
                dst.parent.mkdir(parents=True, exist_ok=True)
                shutil.copytree(src, dst)
                row = old_reg.get(pid) if old_reg else None
                if row and live.get(pid) is None:
                    live.add_project(pid, row["name"], row["state"], row["paths"][0] if row["paths"] else home,
                                     row.get("remote_hash"))
                    for path in row["paths"][1:]:
                        live.add_path(pid, path)
                elif row:
                    live.set_state(pid, row["state"])
                if pid not in result["replaced"]:
                    result["restored"].append(pid)
        finally:
            if old_reg:
                old_reg.close()
            live.close()
    return result
