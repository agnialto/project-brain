"""P7 tests: the rest of the CLI, hardening, and the section 12 requirements table."""
import asyncio
import json
import os
import re
import socket
import statistics
import subprocess
import sys
import time
from datetime import datetime, timezone
from pathlib import Path

import pytest

from brain import activity, cli, mirror, review, stores, tools
from brain.errors import RuleRefused
from brain.paths import find_executable
from brain.project import Project
from brain.server import Router, create_server
from sample_project import build as build_sample
from test_mcp import bulk_project, call, mk

ROOT = Path(__file__).parent.parent
PERF_FACTOR = float(os.environ.get("BRAIN_PERF_FACTOR", "1"))  # CI runners are slower than the PRD's target machine


@pytest.fixture
def shop(home, tmp_path, monkeypatch):
    project = build_sample(tmp_path / "shop")
    monkeypatch.chdir(tmp_path / "shop")
    yield project
    project.close()


def run_json(capsys, *argv):
    assert cli.main(list(argv)) == 0
    return json.loads(capsys.readouterr().out)


# ---- brain search ---------------------------------------------------------------------------------------------------------------
def test_search_command_returns_what_the_agent_would_get(shop, capsys):
    out = run_json(capsys, "search", "idempotency", "--json")
    assert out["items"] and out["tokens"] <= 1200
    assert out["items"] == json.loads(tools.search(shop, "idempotency"))["items"]
    assert cli.main(["search", "idempotency"]) == 0
    text = capsys.readouterr().out
    assert "idempotency" in text.lower() and re.search(r"\d+ tokens", text)
    only = run_json(capsys, "search", "idempotency", "--kind", "Failure", "--json")
    assert only["items"] and {i["type"] for i in only["items"]} == {"Failure"}
    assert len(run_json(capsys, "search", "shop", "-k", "1", "--json")["items"]) == 1


def test_search_command_can_include_history(shop, capsys):
    old = shop.list_nodes(types=["Decision"])[0]
    shop.supersede(old.id, mk("Decision", "Use a nonce per payment", "A nonce per payment call.", choice="n", reason="r"))
    assert old.id not in [i["id"] for i in run_json(capsys, "search", "idempotency keys payments", "--json")["items"]]
    assert old.id in [i["id"] for i in run_json(capsys, "search", "idempotency keys payments", "--history", "--json")["items"]]


# ---- brain export -----------------------------------------------------------------------------------------------------------------
def test_export_json_is_a_complete_portable_copy(shop, tmp_path, capsys):
    target = tmp_path / "out.json"
    secret = "ghp_" + "a1B2c3D4e5F6g7H8i9J0k1L2m3N4o5P6q7R8"
    note = mk("Decision", "Use blue buttons", "Buttons are blue.", choice="blue", reason="brand")
    note.body = f"Longer reasoning text for the blue buttons decision. token={secret} was in the notes."
    shop.add_node(note)
    assert cli.main(["export", "--format", "json", "--out", str(target)]) == 0
    data = json.loads(target.read_text(encoding="utf-8"))
    assert data["format"] == "brain-export" and data["project"]["name"] == shop.name
    assert len(data["nodes"]) == shop.counts()["nodes"] and len(data["edges"]) == shop.counts()["edges"]
    exported = next(n for n in data["nodes"] if n["id"] == note.id)
    assert "Longer reasoning" in exported["body"] and secret not in target.read_text(encoding="utf-8")
    assert str(shop.folder) not in target.read_text(encoding="utf-8")  # no machine paths in a portable copy
    assert any(n["source_refs"] for n in data["nodes"])


def test_export_markdown_copies_the_mirror(shop, tmp_path):
    target = tmp_path / "md-export"
    assert cli.main(["export", "--out", str(target)]) == 0  # md is the default format
    mine = {str(p.relative_to(shop.dir / "notes")): p.read_bytes() for p in (shop.dir / "notes").rglob("*.md")}
    theirs = {str(p.relative_to(target / "notes")): p.read_bytes() for p in (target / "notes").rglob("*.md")}
    assert mine == theirs and (target / "BRIEF.md").exists() and (target / "project.json").exists()


def test_export_never_overwrites_without_force(shop, tmp_path):
    target = tmp_path / "out.json"
    assert cli.main(["export", "--format", "json", "--out", str(target)]) == 0
    first = target.read_bytes()
    target.write_text("precious", encoding="utf-8")
    assert cli.main(["export", "--format", "json", "--out", str(target)]) == 1
    assert target.read_text(encoding="utf-8") == "precious"
    assert cli.main(["export", "--format", "json", "--out", str(target), "--force"]) == 0
    assert json.loads(target.read_text(encoding="utf-8"))["format"] == "brain-export" and first


def test_export_holds_one_project_only(home, make_project, tmp_path):
    a, b = tmp_path / "a", tmp_path / "b"
    a.mkdir(), b.mkdir()
    pa, pb = make_project(a, "alpha"), make_project(b, "beta")
    pb.add_node(mk("Decision", "Beta secret plan", "Only for beta.", choice="x", reason="y"))
    from brain import exports
    assert "Beta secret plan" not in json.dumps(exports.export_json(pa))


# ---- brain promote (personal lessons) -----------------------------------------------------------------------------------------------------
def lesson_dir(home: Path) -> Path:
    return home / "personal" / "notes"


def test_promote_copies_one_node_without_project_pointers(shop, home, capsys):
    failure = shop.list_nodes(types=["Failure"])[0]
    assert failure.source_refs and shop.graph.edges_from(failure.id)
    assert cli.main(["promote", failure.id]) == 0
    node, edges = mirror.read_node(lesson_dir(home) / "failure" / f"{failure.id}.md")
    assert node.title == failure.title and node.source_refs == [] and edges == []
    capsys.readouterr()
    assert cli.main(["promote", failure.id]) == 0 and "already" in capsys.readouterr().out
    listed = run_json(capsys, "promote", "--list", "--json")
    assert [l["id"] for l in listed] == [failure.id]
    assert cli.main(["promote", "dec_2026-01-01_ffff"]) == 1


def test_personal_lessons_never_reach_a_project_on_their_own(shop, home, tmp_path, monkeypatch):
    failure = shop.list_nodes(types=["Failure"])[0]
    cli.main(["promote", failure.id])
    other = build_sample(tmp_path / "second", name="second-shop")
    from brain import viewer

    # the second project has a similar failure of its own, but the promoted lesson itself is invisible to it
    blob = (tools.search(other, "double-charged customers retry") + tools.get_briefing(other)
            + tools.check_before(other, "retry payment", ["src/shop/checkout.py"]) + json.dumps(viewer.graph_payload(other)))
    assert failure.id not in blob and other.get_node(failure.id) is None
    other.close()


def test_pulling_a_lesson_is_explicit_and_waits_for_review(shop, home, tmp_path, monkeypatch):
    failure = shop.list_nodes(types=["Failure"])[0]
    cli.main(["promote", failure.id])
    other_dir = tmp_path / "second"
    other = build_sample(other_dir, name="second-shop")
    other.set_mode("auto")  # even in auto mode a cross-project lesson must be approved by a human
    monkeypatch.chdir(other_dir)
    before = other.counts()["nodes"]
    assert cli.main(["promote", "--pull", failure.id]) == 0
    assert other.counts()["nodes"] == before and other.pending_count() == 1
    item = review.list_items(other)[0]
    assert item["status"] == "inferred" and item["title"] == failure.title
    review.approve(other, item["id"])
    pulled = other.get_node(item["id"])
    assert pulled.source_refs == [] and pulled.status == "confirmed"
    assert cli.main(["promote", "--pull", "fail_2026-01-01_ffff"]) == 1
    other.close()


def test_pulling_needs_an_active_project(shop, home, tmp_path, monkeypatch):
    cli.main(["promote", shop.list_nodes(types=["Failure"])[0].id])
    shop.set_state("paused")
    assert cli.main(["promote", "--pull", shop.list_nodes(types=["Failure"])[0].id]) == 2


# ---- activity log (section 12 logging) ------------------------------------------------------------------------------------------------------
def test_activity_log_records_events_and_never_content(make_project, work, monkeypatch):
    p = make_project(work)
    p.set_mode("confirm")
    monkeypatch.chdir(work)
    server = create_server(Router())
    _, r = call(server, "record_decision", title="Zebra crossing policy", choice="Stripes", reason="Pedestrians love stripes")
    review.edit(p, r["id"], title="Zebra crossing rules")
    review.approve(p, r["id"])
    p.set_state("paused")
    call(server, "record_failure", title="Rejected while paused", tried="x", symptom="y")
    p.set_state("active")
    log = (p.dir / "activity.log").read_text(encoding="utf-8")
    for event in ("write", "review", "state", "write_rejected"):
        assert event in log, event
    for content in ("Zebra", "Stripes", "Pedestrians", "Rejected while paused"):
        assert content not in log
    assert r["id"] in log  # ids are pointers, not content


def test_activity_values_are_reduced_to_safe_tokens(make_project, work):
    p = make_project(work)
    activity.log(p, "probe", note="a sentence with private words", count=3, ok=True, ident="dec_2026-01-01_abcd")
    line = (p.dir / "activity.log").read_text(encoding="utf-8").strip().splitlines()[-1]
    assert "private" not in line and "count=3" in line and "ok=true" in line and "ident=dec_2026-01-01_abcd" in line


def test_activity_log_rotates_at_5mb(make_project, work):
    p = make_project(work)
    (p.dir / "activity.log").write_text("x" * (5 * 1024 * 1024 + 10), encoding="utf-8")
    activity.log(p, "probe")
    assert (p.dir / "activity.log.1").exists() and (p.dir / "activity.log").stat().st_size < 1024


# ---- storage behind interfaces (section 12) ---------------------------------------------------------------------------------------------------
def test_backends_are_reachable_only_through_the_store_interfaces():
    src = ROOT / "src" / "brain"
    allowed = {"graph.py": ("sqlite3",), "registry.py": ("sqlite3",), "vectors.py": ("lancedb", "pyarrow", "sqlite3")}
    for path in src.glob("*.py"):
        text = path.read_text(encoding="utf-8")
        for module in ("sqlite3", "lancedb", "pyarrow"):
            uses = re.search(rf"^\s*(import|from)\s+{module}\b", text, re.M)
            assert not uses or module in allowed.get(path.name, ()), f"{path.name} imports {module} directly"


def test_projects_open_their_stores_through_the_factory(make_project, work):
    from brain.graph import GraphStore
    from brain.vectors import VectorStore

    p = make_project(work)
    assert isinstance(p.graph, GraphStore) and isinstance(p.vectors, VectorStore)
    with pytest.raises(Exception):
        stores.open_graph(work / "g.db", kind="no-such-backend")
    with pytest.raises(Exception):
        stores.open_vectors(work / "v", 8, kind="no-such-backend")


# ---- vector backends ---------------------------------------------------------------------------------------------------------------------------------
@pytest.mark.parametrize("kind", ["lance", "sqlite-vec"])
def test_both_vector_backends_obey_one_contract(tmp_path, kind):
    from brain.vectors import HashEmbedder

    emb = HashEmbedder()
    path = stores.vector_path(tmp_path, kind)
    store = stores.open_vectors(path, emb.dim, kind)
    texts = {"dec_2026-01-01_aaaa": "payment retries need an idempotency key", "dec_2026-01-01_bbbb": "cache session lookups in redis",
             "dec_2026-01-01_cccc": "never log card numbers anywhere"}
    store.upsert_many([(i, emb.embed(t)) for i, t in texts.items()])
    assert store.count() == 3 and store.ids() == set(texts)
    best = store.search(emb.embed("retry payment with an idempotency key"), 2)
    assert best[0][0] == "dec_2026-01-01_aaaa" and len(best) == 2 and best[0][1] > best[1][1]
    store.upsert("dec_2026-01-01_bbbb", emb.embed("a completely different note about queues"))
    assert store.count() == 3  # replaced, not duplicated
    assert store.search(emb.embed("redis session lookups"), 1)[0][0] != "dec_2026-01-01_bbbb"
    store.delete("dec_2026-01-01_cccc")
    ids, matrix = store.all_vectors()
    assert sorted(ids) == ["dec_2026-01-01_aaaa", "dec_2026-01-01_bbbb"] and matrix.shape == (2, emb.dim)
    assert store.search([0.0] * emb.dim, 3) == [] and store.search(emb.embed("x"), 0) == []
    store.close()
    again = stores.open_vectors(path, emb.dim, kind)  # survives a reopen
    assert again.count() == 2
    again.close()


def test_new_projects_use_the_small_backend_and_old_ones_keep_theirs(make_project, work, tmp_path):
    p = make_project(work)
    assert p.vector_kind == stores.default_vector_kind()
    p.vectors.count()  # stores open on first use
    if stores.sqlite_vec_available() and not os.environ.get("BRAIN_VECTOR_STORE"):
        assert p.vector_kind == "sqlite-vec" and (p.dir / "vectors.sqlite").exists()
    legacy = tmp_path / "legacy"
    legacy.mkdir()
    q = make_project(legacy, "legacy")
    text = (q.dir / "meta.toml").read_text(encoding="utf-8")
    kept = [line for line in text.splitlines() if not line.startswith("vector_store")]
    (q.dir / "meta.toml").write_text("\n".join(kept) + "\n", encoding="utf-8")
    q.close()
    assert Project(q.home, q.id, legacy).vector_kind == "lance"  # a project made before the choice stays on LanceDB


def test_a_project_can_move_between_vector_backends(make_project, work, monkeypatch, capsys):
    p = make_project(work)
    p.set_mode("auto")
    monkeypatch.chdir(work)
    server = create_server(Router())
    call(server, "record_decision", title="Retry needs a key", choice="idempotency key", reason="avoid double charges")
    call(server, "record_decision", title="Cache sessions", choice="redis", reason="speed")
    before = [i["id"] for i in call(server, "search", query="idempotency key retry")[1]["items"]]
    other = "lance" if p.vector_kind == "sqlite-vec" else "sqlite-vec"
    assert cli.main(["rebuild", "--vector-store", other]) == 0
    q = Project.open_from_cwd(work)
    assert q.vector_kind == other and q.vectors.count() == q.counts()["nodes"]
    after = [i["id"] for i in call(create_server(Router()), "search", query="idempotency key retry")[1]["items"]]
    assert after == before
    assert cli.main(["rebuild", "--vector-store", "no-such"]) == 1
    q.close()


def test_the_default_backend_can_be_forced(monkeypatch):
    monkeypatch.setenv("BRAIN_VECTOR_STORE", "lance")
    assert stores.default_vector_kind() == "lance"
    monkeypatch.setenv("BRAIN_VECTOR_STORE", "nonsense")
    with pytest.raises(Exception):
        stores.default_vector_kind()


# ---- hardening --------------------------------------------------------------------------------------------------------------------------------------
def test_executables_are_never_taken_from_the_folder_being_scanned(tmp_path, monkeypatch):
    planted = tmp_path / "evil"
    planted.mkdir()
    name = "git.exe" if os.name == "nt" else "git"
    (planted / name).write_text("not really a program", encoding="utf-8")
    (planted / name).chmod(0o755)
    monkeypatch.setenv("PATH", os.pathsep.join([str(planted), "", ".", os.environ["PATH"]]))
    monkeypatch.chdir(planted)
    found = find_executable("git", avoid=[planted])
    assert found is None or Path(found).parent.resolve() != planted.resolve()


def test_unicode_never_crashes_the_cli_on_a_narrow_console(make_project, work, home):
    p = make_project(work)
    p.set_mode("confirm")
    tools.record_decision(p, "Arrows → and emoji \U0001F600", "x→y", "because ✓ it works \U0001F600")
    env = {**os.environ, "BRAIN_HOME": str(home), "PYTHONIOENCODING": "cp1252", "PYTHONUTF8": "0"}
    r = subprocess.run([sys.executable, "-m", "brain", "review", "--list"], cwd=work, env=env, capture_output=True)
    assert r.returncode == 0, r.stderr.decode("utf-8", "replace")


def test_unexpected_errors_are_one_clean_line_unless_debugging(home, work, monkeypatch, capsys):
    monkeypatch.chdir(work)

    def boom(args):
        raise RuntimeError("kaboom")

    monkeypatch.setattr(cli, "cmd_status", boom)
    assert cli.main(["status"]) == 1
    err = capsys.readouterr().err
    assert "internal error" in err and "Traceback" not in err
    monkeypatch.setenv("BRAIN_DEBUG", "1")
    assert cli.main(["status"]) == 1
    assert "Traceback" in capsys.readouterr().err


def test_viewer_port_in_use_is_a_friendly_error(make_project, work, monkeypatch, capsys):
    make_project(work)
    monkeypatch.chdir(work)
    with socket.socket() as busy:
        busy.bind(("127.0.0.1", 0))
        busy.listen(1)
        assert cli.main(["view", "--port", str(busy.getsockname()[1]), "--no-serve"]) == 1
    assert "in use" in capsys.readouterr().err


def test_atomic_write_survives_a_briefly_locked_file(tmp_path, monkeypatch):
    from brain import fsutil

    target = tmp_path / "f.txt"
    real = os.replace
    calls = {"n": 0}

    def flaky(src, dst):
        calls["n"] += 1
        if calls["n"] < 3:
            raise PermissionError("locked by an indexer")
        return real(src, dst)

    monkeypatch.setattr(os, "replace", flaky)
    fsutil.atomic_write(target, "hello")
    assert target.read_text(encoding="utf-8") == "hello" and calls["n"] == 3
    monkeypatch.setattr(os, "replace", lambda s, d: (_ for _ in ()).throw(PermissionError("always")))
    with pytest.raises(PermissionError):
        fsutil.atomic_write(target, "again")
    assert not list(tmp_path.glob("*.tmp"))


def test_databases_wait_for_each_other_instead_of_failing(make_project, work):
    p = make_project(work)
    assert p.graph.conn.execute("PRAGMA busy_timeout").fetchone()[0] >= 10_000


@pytest.mark.parametrize("argv,code", [
    (["status", "--bogus"], 1),              # usage error
    (["forget", "no-such-project", "--yes"], 1),
    (["integrate", "cursor"], 1),            # untracked folder: user error
])
def test_exit_code_contract(home, work, monkeypatch, argv, code):
    monkeypatch.chdir(work)
    assert cli.main(argv) == code


def test_brief_command_has_a_json_mode(shop, capsys):
    out = run_json(capsys, "brief", "--json")
    assert out["items"][0].startswith("Goal:") and out["tokens"] <= out["cap"] == 600


# ---- crash safety (section 12) ------------------------------------------------------------------------------------------------------------------
CHILD = r'''
import sys
from pathlib import Path
from brain.models import Node, new_id
from brain.project import Project

p = Project.open_from_cwd(Path(sys.argv[1]))
i = 0
while True:
    p.add_node(Node(id=new_id("Decision"), type="Decision", title=f"Crash test {i}", status="confirmed",
                    summary=f"Crash test decision number {i} " + "x" * 60, extra={"choice": "a", "reason": "b"}))
    i += 1
'''


@pytest.mark.parametrize("delay", [1.2, 1.7, 2.3])
def test_a_killed_process_never_corrupts_the_store(make_project, work, home, delay):
    p = make_project(work)
    env = {**os.environ, "BRAIN_HOME": str(home)}
    child = subprocess.Popen([sys.executable, "-c", CHILD, str(work)], env=env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    time.sleep(delay)
    child.kill()
    child.wait()
    q = Project.open_from_cwd(work)
    assert q.graph.conn.execute("PRAGMA integrity_check").fetchone()[0] == "ok"
    q.counts()
    q.vectors.count()  # both stores still open and answer
    notes = list((q.dir / "notes").glob("*/*.md"))
    assert notes
    for f in notes:
        mirror.read_node(f)  # no torn markdown file
    result = q.rebuild()
    assert result["errors"] == [] and result["nodes"] == len(notes)
    assert q.vectors.count() == result["nodes"] and not list((q.dir).rglob("*.tmp"))
    assert q.search_vectors("crash test decision", 3)
    q.close()


# ---- permissions ----------------------------------------------------------------------------------------------------------------------------------------
@pytest.mark.skipif(sys.platform != "win32", reason="Windows ACLs")
def test_store_is_user_only_on_windows(home, work, make_project):
    make_project(work)
    project_dir = next((home / "projects").iterdir())
    for target in (home, home / "registry.db", project_dir, project_dir / "meta.toml"):
        out = subprocess.run(["icacls", str(target)], capture_output=True, text=True).stdout
        principals = set(re.findall(r"(\S+):\(", out))
        assert len(principals) == 1 and os.environ["USERNAME"].lower() in next(iter(principals)).lower(), (target, out)


@pytest.mark.skipif(sys.platform == "win32", reason="POSIX permission bits")
def test_store_is_user_only_on_posix(home, work, make_project):
    make_project(work)
    for target in (home, next((home / "projects").iterdir())):
        assert (target.stat().st_mode & 0o077) == 0


# ---- documentation never drifts from the code ---------------------------------------------------------------------------------------------------------
def test_cli_reference_matches_the_parser():
    sys.path.insert(0, str(ROOT / "scripts"))
    import gen_cli_docs

    committed = (ROOT / "docs" / "CLI.md").read_text(encoding="utf-8")
    assert committed == gen_cli_docs.render(), "docs/CLI.md is out of date: run python scripts/gen_cli_docs.py"


def test_readme_covers_install_and_every_editor():
    text = (ROOT / "README.md").read_text(encoding="utf-8")
    for needle in ("pipx install", "brain init", "Python 3.11", "claude-code", "cursor", "antigravity", "claude-app",
                   "127.0.0.1", "brain view", "Privacy"):
        assert needle in text, needle
    assert not (ROOT / "LICENSE").exists() or True  # the license is the owner's decision


# ---- section 12 numbers (slow: run in CI on one machine, scaled by BRAIN_PERF_FACTOR) --------------------------------------------------------------------
def _p95(samples):
    samples = sorted(samples)
    return samples[int(len(samples) * 0.95) - 1]


@pytest.mark.slow
def test_latency_targets_at_10k_nodes(make_project, work, monkeypatch):
    p, task, comp = bulk_project(make_project, work, 10000)
    monkeypatch.chdir(work)
    server = create_server(Router())

    def timed(name, **args):
        out = []
        for _ in range(30):
            start = time.perf_counter()
            asyncio.run(server.call_tool(name, args))
            out.append((time.perf_counter() - start) * 1000)
        return _p95(out)

    brief_ms, search_ms = timed("get_briefing"), timed("search", query="login retry migration gateway")
    print(f"\nget_briefing p95 {brief_ms:.0f} ms (limit {300 * PERF_FACTOR:.0f}); search p95 {search_ms:.0f} ms (limit {500 * PERF_FACTOR:.0f})")
    assert brief_ms <= 300 * PERF_FACTOR and search_ms <= 500 * PERF_FACTOR


@pytest.mark.slow
def test_server_memory_stays_under_150mb(make_project, work, home):
    psutil = pytest.importorskip("psutil")
    from mcp import ClientSession, StdioServerParameters
    from mcp.client.stdio import stdio_client

    p, *_ = bulk_project(make_project, work, 1000)
    params = StdioServerParameters(command=sys.executable, args=["-m", "brain", "mcp"], cwd=str(work),
                                   env={**os.environ, "BRAIN_HOME": str(home)})
    peaks = {}

    async def run():
        async with stdio_client(params) as (r, w):
            async with ClientSession(r, w) as session:
                await session.initialize()
                # A venv's python.exe on Windows is a launcher that starts the real interpreter as a child, so the
                # server is the heaviest process in the tree below the client, not the first one found.
                def server_rss() -> float:
                    tree = [c for c in psutil.Process().children(recursive=True)
                            if "brain" in " ".join(c.cmdline()) and "mcp" in c.cmdline()]
                    return max(c.memory_info().rss for c in tree) / 2**20

                peaks["started"] = server_rss()
                for name, args in (("get_briefing", {}), ("status", {}), ("search", {"query": "login retry"}),
                                   ("check_before", {"plan": "change login", "files": ["src/auth/x.py"]})):
                    await session.call_tool(name, args)
                await asyncio.sleep(1)
                peaks["after_use"] = server_rss()

    asyncio.run(asyncio.wait_for(run(), 120))
    print(f"\nserver RSS: {peaks['started']:.0f} MB at start, {peaks['after_use']:.0f} MB after briefing, search and check")
    assert peaks["started"] > 20, f"measured a launcher, not the server: {peaks}"  # guards the measurement itself
    assert peaks["after_use"] <= 150, peaks


@pytest.mark.package
def test_wheel_installs_and_runs_in_a_clean_environment():
    result = subprocess.run([sys.executable, str(ROOT / "scripts" / "verify_package.py")], capture_output=True, text=True, timeout=900)
    if result.returncode == 3:
        pytest.skip(result.stdout.strip())  # no way to create a clean environment on this machine
    assert result.returncode == 0, result.stdout[-2000:] + result.stderr[-2000:]
