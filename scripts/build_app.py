"""Builds the Windows app: the PyInstaller bundle, the portable zip and (if Inno Setup is installed) the installer.

    python scripts/build_app.py [--out build/app] [--skip-installer]

Outputs in --out: dist/Project Brain/ (the bundle), ProjectBrain-portable.zip, ProjectBrainSetup.exe.
The executables are unsigned, so Windows SmartScreen warns on first run. Signing needs a certificate.
"""
import argparse
import os
import shutil
import subprocess
import sys
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
INNO_CANDIDATES = (
    Path(os.environ.get("LOCALAPPDATA", "")) / "Programs" / "Inno Setup 6" / "ISCC.exe",
    Path(os.environ.get("ProgramFiles(x86)", "")) / "Inno Setup 6" / "ISCC.exe",
    Path(os.environ.get("ProgramFiles", "")) / "Inno Setup 6" / "ISCC.exe",
)


def version() -> str:
    text = (ROOT / "src" / "brain" / "__init__.py").read_text(encoding="utf-8")
    return next(line.split('"')[1] for line in text.splitlines() if line.startswith("__version__"))


def run(cmd: list[str]) -> None:
    print("+", " ".join(str(c) for c in cmd))
    subprocess.run([str(c) for c in cmd], cwd=ROOT, check=True)


def clean(folder: Path) -> None:
    """rmtree that also removes read-only files (PyInstaller copies keep the read-only bit of the source package files)."""
    def writable(func, path, _err):
        os.chmod(path, 0o700)
        func(path)
    if folder.exists():
        shutil.rmtree(folder, onexc=writable) if sys.version_info >= (3, 12) else shutil.rmtree(folder, onerror=writable)


def make_zip(bundle: Path, target: Path) -> None:
    target.unlink(missing_ok=True)
    with zipfile.ZipFile(target, "w", zipfile.ZIP_DEFLATED) as z:
        for path in sorted(bundle.rglob("*")):
            if path.is_file():
                z.write(path, Path("Project Brain") / path.relative_to(bundle))


def main(argv=None) -> int:
    p = argparse.ArgumentParser()
    p.add_argument("--out", default="build/app")
    p.add_argument("--skip-installer", action="store_true")
    args = p.parse_args(argv)
    out = (ROOT / args.out).resolve()
    dist, work = out / "dist", out / "work"
    clean(dist)

    icon_dir = ROOT / "build" / "icon"
    run([sys.executable, "packaging/make_icon.py", icon_dir])
    run([sys.executable, "-m", "PyInstaller", "packaging/ProjectBrain.spec", "--noconfirm", "--distpath", dist, "--workpath", work])
    bundle = dist / "Project Brain"
    for exe in ("ProjectBrain.exe", "brain.exe"):
        if not (bundle / exe).is_file():
            print(f"build failed: {exe} is missing from the bundle")
            return 1

    zip_path = out / "ProjectBrain-portable.zip"
    make_zip(bundle, zip_path)
    print(f"portable zip: {zip_path} ({zip_path.stat().st_size // 1_000_000} MB)")

    if args.skip_installer:
        return 0
    iscc = next((c for c in INNO_CANDIDATES if c.is_file()), None)
    if iscc is None:
        print("Inno Setup 6 not found: skipped the installer (the zip is complete). Install it from jrsoftware.org to build ProjectBrainSetup.exe.")
        return 0
    run([iscc, f"/DAppVersion={version()}", f"/DSourceDir={bundle}", f"/DOutDir={out}", f"/DIconFile={icon_dir / 'ProjectBrain.ico'}",
         "packaging/installer.iss"])
    print(f"installer: {out / 'ProjectBrainSetup.exe'}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
