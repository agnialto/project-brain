"""End-to-end check of the built Windows app, against a temporary BRAIN_HOME (your real ~/.brain is never touched).

    python scripts/verify_app.py [--out build/app]

1. the bundle: both executables run, the CLI flow and an MCP round trip pass (scripts/verify_frozen.py)
2. the portable zip unpacks and starts
3. ProjectBrain.exe --selftest opens a real WebView2 window and calls the bridge
4. the installer installs per-user into a temp folder, the installed app works, the uninstaller removes it
   and leaves the data folder alone
Prints "app OK" and exits 0 only if every step passed.
"""
import argparse
import json
import os
import subprocess
import sys
import tempfile
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
START_MENU = Path(os.environ.get("APPDATA", "")) / "Microsoft" / "Windows" / "Start Menu" / "Programs" / "Project Brain.lnk"


def step(msg):
    print(f"-- {msg}", flush=True)


def check(cond, msg):
    if not cond:
        print(f"FAIL: {msg}")
        sys.exit(1)


def selftest(app_dir: Path, home: Path, tag: str):
    result = home / f"{tag}.json"
    env = {**os.environ, "BRAIN_HOME": str(home)}
    proc = subprocess.run([str(app_dir / "ProjectBrain.exe"), "--selftest", "--result", str(result)], env=env, timeout=120)
    check(proc.returncode == 0 and result.is_file(), f"{tag}: ProjectBrain.exe --selftest exited {proc.returncode}")
    data = json.loads(result.read_text(encoding="utf-8"))
    check(data.get("ok") and data.get("bridge") == "function", f"{tag}: the window bridge did not answer: {data}")


def main(argv=None) -> int:
    p = argparse.ArgumentParser()
    p.add_argument("--out", default="build/app")
    out = (ROOT / p.parse_args(argv).out).resolve()
    bundle = out / "dist" / "Project Brain"
    setup, zip_path = out / "ProjectBrainSetup.exe", out / "ProjectBrain-portable.zip"
    for f in (bundle / "ProjectBrain.exe", bundle / "brain.exe", setup, zip_path):
        check(f.exists(), f"missing {f}; run scripts/build_app.py first")

    with tempfile.TemporaryDirectory(prefix="bz_app_") as tmp:
        tmp = Path(tmp)
        home = tmp / "home"
        home.mkdir()

        step("bundle: CLI flow and MCP round trip")
        check(subprocess.run([sys.executable, str(ROOT / "scripts" / "verify_frozen.py"), str(bundle)]).returncode == 0, "verify_frozen failed on the bundle")

        step("bundle: window selftest")
        selftest(bundle, home, "bundle")

        step("portable zip: unpack and start")
        unpacked = tmp / "portable"
        with zipfile.ZipFile(zip_path) as z:
            z.extractall(unpacked)
        selftest(unpacked / "Project Brain", home, "portable")
        check(subprocess.run([str(unpacked / "Project Brain" / "brain.exe"), "--version"], capture_output=True).returncode == 0, "portable brain.exe --version")

        step("installer: silent per-user install into a temp folder")
        target = tmp / "Project Brain"
        r = subprocess.run([str(setup), "/VERYSILENT", "/SUPPRESSMSGBOXES", "/NORESTART", "/SP-", f"/DIR={target}"], timeout=300)
        check(r.returncode == 0, f"installer exited {r.returncode}")
        check((target / "ProjectBrain.exe").is_file() and (target / "brain.exe").is_file(), "installed files are missing")
        check(START_MENU.exists(), f"no Start-menu shortcut at {START_MENU}")
        selftest(target, home, "installed")
        check(subprocess.run([sys.executable, str(ROOT / "scripts" / "verify_frozen.py"), str(target)]).returncode == 0, "verify_frozen failed on the installed copy")

        step("installer: uninstall leaves data, removes the app")
        marker = home / "keep.txt"
        marker.write_text("data", encoding="utf-8")
        unins = sorted(target.glob("unins*.exe"))
        check(unins, "no uninstaller was installed")
        r = subprocess.run([str(unins[0]), "/VERYSILENT", "/SUPPRESSMSGBOXES", "/NORESTART"], timeout=300)
        check(r.returncode == 0, f"uninstaller exited {r.returncode}")
        check(not (target / "ProjectBrain.exe").exists(), "the app is still installed after uninstalling")
        check(not START_MENU.exists(), "the Start-menu shortcut survived uninstalling")
        check(marker.is_file(), "uninstalling deleted the data folder")
    print("app OK")
    return 0


if __name__ == "__main__":
    sys.exit(main())
