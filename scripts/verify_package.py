"""Build the wheel, install it into a clean virtual environment, and use it the way a user would.

Run by `pytest -m package` and by CI on every operating system. Exits 0 and prints "package OK" on success.
"""
import importlib.util
import json
import os
import shutil
import subprocess
import sys
import tempfile
import venv
import zipfile
from pathlib import Path

ROOT = Path(__file__).parent.parent
SKIPPED = 3  # exit code meaning "could not run here", which CI treats as a failure and pytest as a skip
STATIC = ("viewer_static/index.html", "viewer_static/app.js", "viewer_static/app.css")


def run(cmd, **kw):
    r = subprocess.run([str(c) for c in cmd], capture_output=True, text=True, **kw)
    if r.returncode != 0:
        print(f"FAILED: {' '.join(map(str, cmd))}\n{r.stdout[-1500:]}\n{r.stderr[-1500:]}")
        sys.exit(1)
    return r.stdout


def main() -> None:
    work = Path(tempfile.mkdtemp(prefix="bpkg"))
    try:
        dist = work / "dist"
        run([sys.executable, "-m", "build", "--outdir", dist, ROOT])
        wheel = next(dist.glob("*.whl"))
        sdist = next(dist.glob("*.tar.gz"))
        with zipfile.ZipFile(wheel) as z:
            names = z.namelist()
            missing = [s for s in STATIC if f"brain/{s}" not in names]
            assert not missing, f"wheel is missing {missing}"
            assert not any(n.startswith(("tests/", "scripts/")) for n in names), "tests or scripts leaked into the wheel"
            entry = next(n for n in names if n.endswith("entry_points.txt"))
            assert "brain = brain.cli:main" in z.read(entry).decode(), "no `brain` command in the wheel"
        print(f"built {wheel.name} and {sdist.name}")

        env_dir = work / "venv"
        bindir = env_dir / ("Scripts" if os.name == "nt" else "bin")
        py = bindir / ("python.exe" if os.name == "nt" else "python")
        if importlib.util.find_spec("ensurepip") is not None:
            venv.EnvBuilder(with_pip=True).create(env_dir)
            installer = [py, "-m", "pip"]
        else:  # some Linux Pythons ship ensurepip in a separate package; uv can make the environment instead
            uv = shutil.which("uv")
            if uv is None:
                print("SKIP: this Python has no ensurepip (install python3-venv) and uv is not available")
                sys.exit(SKIPPED)
            run([uv, "venv", env_dir])
            installer = [uv, "pip"]
        uv_style = installer[-1] == "pip" and Path(str(installer[0])).name.startswith("uv")
        target = ["--python", py] if uv_style else []
        run([*installer, "install", *target, "--quiet", wheel])
        run([*installer, "check", *target])
        brain = bindir / ("brain.exe" if os.name == "nt" else "brain")

        home, project = work / "home", work / "my-project"
        (project / "src" / "app").mkdir(parents=True)
        (project / "README.md").write_text("# Smoke\n\nA project used to check the installed package.\n", encoding="utf-8")
        (project / "src" / "app" / "main.py").write_text("# TODO: add tests\nprint('hi')\n", encoding="utf-8")
        env = {**os.environ, "BRAIN_HOME": str(home), "BRAIN_NO_OLLAMA": "1"}

        def brain_cmd(*args, **kw):
            return run([brain, *args], cwd=project, env=env, **kw)

        assert brain_cmd("--version").strip()
        brain_cmd("init", "--yes", "--name", "smoke")
        answers = work / "answers.json"
        answers.write_text(json.dumps({"goal": "Check the installed package", "next": "Ship it"}), encoding="utf-8")
        brain_cmd("interview", "--answers", answers)
        brain_cmd("review", "--approve-all", "--commit", "--yes")
        assert json.loads(brain_cmd("status", "--json"))["state"] == "active"
        assert "Goal: Check the installed package" in brain_cmd("brief")
        brain_cmd("search", "package")
        brain_cmd("doctor")
        brain_cmd("integrate", "claude-code", "--yes")
        brain_cmd("export", "--format", "json", "--out", work / "export.json")
        assert "127.0.0.1" in brain_cmd("view", "--no-serve")

        probe = work / "probe.py"
        probe.write_text(
            "import asyncio, json, os, sys\n"
            "from mcp import ClientSession, StdioServerParameters\n"
            "from mcp.client.stdio import stdio_client\n"
            "async def main():\n"
            "    params = StdioServerParameters(command=sys.argv[1], args=['mcp'], cwd=sys.argv[2], env=dict(os.environ))\n"
            "    async with stdio_client(params) as (r, w):\n"
            "        async with ClientSession(r, w) as s:\n"
            "            await s.initialize()\n"
            "            tools = await s.list_tools()\n"
            "            out = await s.call_tool('get_briefing', {})\n"
            "            print(json.dumps({'tools': len(tools.tools), 'brief': out.content[0].text}))\n"
            "asyncio.run(asyncio.wait_for(main(), 60))\n", encoding="utf-8")
        answer = json.loads(run([py, probe, brain, project], env=env).strip().splitlines()[-1])
        assert answer["tools"] == 11 and "Check the installed package" in answer["brief"], answer
        print("package OK")
    finally:
        shutil.rmtree(work, ignore_errors=True)


if __name__ == "__main__":
    main()
