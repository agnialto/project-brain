"""Use a built Project Brain folder like a user would: the CLI flow, hooks, maintenance and a real MCP round trip.

    python scripts/verify_frozen.py "build/app/dist/Project Brain"

Everything runs against a temporary BRAIN_HOME, so your real memory is never touched. Prints "frozen OK" on success.
"""
import asyncio
import json
import os
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path


def fail(message: str) -> None:
    print(f"FAILED: {message}")
    sys.exit(1)


def main() -> None:
    dist = Path(sys.argv[1]).resolve()
    brain = dist / "brain.exe"
    if not brain.is_file():
        fail(f"{brain} does not exist")
    work = Path(tempfile.mkdtemp(prefix="bfrz"))
    try:
        home, project = work / "home", work / "my-project"
        (project / "src" / "app").mkdir(parents=True)
        (project / "README.md").write_text("# Smoke\n\nA project used to check the frozen build.\n", encoding="utf-8")
        (project / "src" / "app" / "main.py").write_text("# TODO: add tests\nprint('hi')\n", encoding="utf-8")
        env = {**os.environ, "BRAIN_HOME": str(home), "BRAIN_NO_OLLAMA": "1"}

        def run(*args, cwd=project, stdin=None, check=True):
            r = subprocess.run([str(brain), *map(str, args)], cwd=cwd, env=env, capture_output=True, text=True,
                               input=stdin, timeout=180)
            if check and r.returncode != 0:
                fail(f"brain {' '.join(map(str, args))} exited {r.returncode}\n{r.stdout[-800:]}\n{r.stderr[-800:]}")
            return r.stdout

        assert run("--version").strip()
        run("init", "--yes", "--name", "frozen-smoke")
        answers = work / "answers.json"
        answers.write_text(json.dumps({"goal": "Check the frozen build", "next": "Ship it"}), encoding="utf-8")
        run("interview", "--answers", answers)
        run("review", "--approve-all", "--commit", "--yes")
        status = json.loads(run("status", "--json"))
        if status["state"] != "active":
            fail(f"project is {status['state']}")
        if "Goal: Check the frozen build" not in run("brief"):
            fail("brief does not show the goal")
        run("search", "frozen")
        run("doctor")
        run("export", "--format", "json", "--out", work / "export.json")
        if "127.0.0.1" not in run("view", "--no-serve"):
            fail("viewer did not print a loopback address")
        # static files must be inside the bundle
        if not (dist / "_internal" / "brain" / "viewer_static" / "index.html").is_file():
            fail("viewer_static is not in the bundle")

        # integrate must write the bundled exe, not python -m brain
        run("integrate", "claude-code", "--yes")
        mcp = json.loads((project / ".mcp.json").read_text(encoding="utf-8"))["mcpServers"]["brain"]
        if Path(mcp["command"]).resolve() != brain.resolve() or mcp["args"][:1] != ["mcp"]:
            fail(f"integrate wrote {mcp}")
        settings = json.loads((project / ".claude" / "settings.local.json").read_text(encoding="utf-8"))
        hook = settings["hooks"]["SessionStart"][0]["hooks"][0]
        if Path(hook["command"]).resolve() != brain.resolve() or hook["args"] != ["hook", "session-start"]:
            fail(f"hook entry is {hook}")

        # hooks run as the editor would run them
        out = run("hook", "session-start", stdin=json.dumps({"source": "startup", "session_id": "s1", "cwd": str(project)}))
        if "Goal: Check the frozen build" not in out:
            fail(f"session-start hook printed {out!r}")
        quiet = work / "elsewhere"
        quiet.mkdir()
        if run("hook", "session-start", cwd=quiet, stdin="{}") != "" or any(quiet.iterdir()):
            fail("hook is not silent in an untracked folder")

        # the maintenance command the MCP server spawns when frozen
        run("maintain", "--json")

        # a real MCP session against the frozen server, using the MCP client from the current environment
        from mcp import ClientSession, StdioServerParameters
        from mcp.client.stdio import stdio_client

        async def session():
            params = StdioServerParameters(command=str(brain), args=["mcp"], cwd=str(project), env=env)
            async with stdio_client(params) as (r, w):
                async with ClientSession(r, w) as s:
                    await s.initialize()
                    tools = await s.list_tools()
                    brief = await s.call_tool("get_briefing", {})
                    found = await s.call_tool("search", {"query": "frozen build"})
                    return len(tools.tools), brief.content[0].text, found.content[0].text

        n, brief_text, search_text = asyncio.run(asyncio.wait_for(session(), 90))
        if n != 11 or "Check the frozen build" not in brief_text or '"tracked":true' not in search_text:
            fail(f"MCP round trip: {n} tools, {brief_text[:120]!r}")
        size = sum(f.stat().st_size for f in dist.rglob("*") if f.is_file()) / 2**20
        print(f"bundle size: {size:.0f} MB")
        print("frozen OK")
    finally:
        shutil.rmtree(work, ignore_errors=True)


if __name__ == "__main__":
    main()
