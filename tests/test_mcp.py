"""P2 acceptance tests: token caps, tool schemas, gates, untracked no-op, isolation."""
import asyncio
import json
import sys
from pathlib import Path

import pytest

from brain import cli
from brain.errors import ValidationError
from brain.models import Edge, Node, new_id
from brain.server import TOOL_NAMES, Router, create_server
from brain.tokens import count_tokens

CAPS = {"get_briefing": 600, "search": 1200, "list_clusters": 300, "get_cluster": 1200,
        "get_node": 400, "check_before": 500, "status": 80}
LONG = ("The migration layer keeps legacy tables readable while new writes go through the typed "
        "gateway and every retry is idempotent so partial failures never corrupt state at all. ")


def call(server, name, **args):
    """Call a tool in-process; returns (raw_text, parsed_json)."""
    result = asyncio.run(server.call_tool(name, args))
    text = result.content[0].text
    return text, json.loads(text)


def server_for(project_arg=None):
    return create_server(Router(project_arg=project_arg, source="claude-code"))


_ISSUED: set[str] = set()


def mk(type_, title, summary, status="confirmed", **extra):
    node_id = new_id(type_)
    while node_id in _ISSUED:  # a fixture of thousands of nodes must never reuse an id
        node_id = new_id(type_)
    _ISSUED.add(node_id)
    return Node(id=node_id, type=type_, title=title, summary=summary[:300], status=status, extra=extra)


def bulk_project(make_project, folder, n):
    """A project with n mixed nodes plus the structural ones the tools look for."""
    p = make_project(folder)
    items = [(mk("Project", "Demo project", "A demo project.", goal="Ship the demo", stack=["python"]), [])]
    comp = mk("Component", "Auth module", "Handles login.", paths=["src/auth"], kind="module")
    items.append((comp, []))
    task = mk("Task", "Fix login flow", "Fix login flow [doing]", state="doing", next_step="Add token refresh")
    items.append((task, [Edge("", comp.id, "TOUCHES")]))
    for i in range(n):
        kind = i % 4
        if kind == 0:
            node = mk("Decision", f"Decision {i} about caching", f"{LONG}{i}", choice="x", reason="y")
        elif kind == 1:
            node = mk("Failure", f"Failure {i} login retry", f"{LONG}{i}", tried="a", symptom="b", severity="high")
        elif kind == 2:
            node = mk("Constraint", f"Constraint {i} limits", f"{LONG}{i}", rule="never do x")
        else:
            node = mk("Component", f"Component {i}", f"{LONG}{i}", paths=[f"src/mod{i}"])
        node.cluster_id = "big" if i % 2 == 0 else f"c{i % 50}"
        items.append((node, [Edge("", comp.id, "TOUCHES")] if i % 7 == 0 else []))
    p.add_many(items)
    clusters = [{"id": "big", "title": "Everything even", "line": LONG, "size": n // 2}] + [
        {"id": f"c{j}", "title": f"Cluster number {j}", "line": LONG, "size": 5} for j in range(300)]
    (p.dir / "clusters.json").write_text(json.dumps(clusters), encoding="utf-8")
    return p, task, comp


# ---- tool surface --------------------------------------------------------------------------------
def test_exactly_eleven_tools_and_no_project_argument():
    server = server_for()
    tools = asyncio.run(server.list_tools())
    names = {t.name for t in tools}
    assert names == set(TOOL_NAMES) and len(names) == 11
    for forbidden in ("init", "create_project", "forget", "delete_project", "approve", "list_projects", "use"):
        assert forbidden not in names
    for t in tools:
        assert "project" not in (t.input_schema.get("properties") or {})


def test_tool_schemas_fit_1500_tokens():
    tools = asyncio.run(server_for().list_tools())
    payload = json.dumps([{"name": t.name, "description": t.description, "inputSchema": t.input_schema}
                          for t in tools], separators=(",", ":"))
    assert count_tokens(payload) <= 1500, count_tokens(payload)


# ---- R1: untracked folder -------------------------------------------------------------------------
def test_untracked_every_tool_returns_tracked_false_and_creates_nothing(home, work, monkeypatch):
    monkeypatch.chdir(work)
    server = server_for()
    args = {"get_briefing": {}, "search": {"query": "x"}, "list_clusters": {}, "get_cluster": {"cluster_id": "c"},
            "get_node": {"id": "dec_2026-01-01_aaaa"}, "check_before": {"plan": "x"}, "status": {},
            "record_decision": {"title": "t", "choice": "c", "reason": "r"},
            "record_failure": {"title": "t", "tried": "a", "symptom": "b"},
            "update_task": {"title": "t", "state": "todo"},
            "end_session": {"done": [], "in_progress": [], "next_step": "n"}}
    for name in TOOL_NAMES:
        text, data = call(server, name, **args[name])
        assert data == {"tracked": False}, name
        assert count_tokens(text) <= 12
    assert list(work.iterdir()) == []
    assert not home.exists()


# ---- R9: gates ----------------------------------------------------------------------------------------
@pytest.mark.parametrize("state", ["onboarding", "paused"])
def test_write_tools_rejected_unless_active(make_project, work, monkeypatch, state):
    p = make_project(work, activate=False)
    if state == "paused":
        p.set_state("active")
        p.set_state("paused")
    monkeypatch.chdir(work)
    server = server_for()
    writes = {"record_decision": {"title": "t", "choice": "c", "reason": "r"},
              "record_failure": {"title": "t", "tried": "a", "symptom": "b"},
              "update_task": {"title": "t", "state": "todo"},
              "end_session": {"done": [], "in_progress": [], "next_step": "n"}}
    for name, args in writes.items():
        text, data = call(server, name, **args)
        assert state in data["rejected"] and "\n" not in data["rejected"], name
    assert p.counts()["nodes"] == 0 and not (p.dir / "pending").exists()


# ---- token caps (R4) ------------------------------------------------------------------------------------------
@pytest.mark.parametrize("n", [100, 1000, 10000])
def test_every_read_tool_stays_under_cap(make_project, work, monkeypatch, n):
    p, task, comp = bulk_project(make_project, work, n)
    monkeypatch.chdir(work)
    server = server_for()
    some_id = p.list_nodes(types=["Decision"])[0].id
    cases = [
        ("get_briefing", {}), ("status", {}), ("list_clusters", {}), ("get_cluster", {"cluster_id": "big"}),
        ("search", {"query": "login retry migration gateway", "k": 10}),
        ("search", {"query": "x " * 400, "k": 10}),
        ("get_node", {"id": some_id, "expand": True}), ("get_node", {"id": comp.id, "expand": True}),
        ("check_before", {"plan": "change the login retry migration " * 20, "files": ["src/auth/login.py"] * 30}),
    ]
    for name, args in cases:
        text, data = call(server, name, **args)
        cap = CAPS[name]
        assert count_tokens(text) <= cap, (name, count_tokens(text))
        assert data["tokens"] == count_tokens(text), name  # the server reports its own size honestly
    big, d = call(server, "get_cluster", cluster_id="big")
    if n >= 1000:
        assert d["more_available"] > 0 and d.get("more_via")
    _, d = call(server, "list_clusters")
    assert d["more_available"] > 0  # 301 cards cannot fit in 300 tokens


def test_get_node_cuts_oversized_body_to_cap(make_project, work, monkeypatch):
    p = make_project(work)
    n = mk("Decision", "Huge note", "Short.", choice="a", reason="b")
    n.body = "word " * 5000
    p.add_node(n)
    monkeypatch.chdir(work)
    text, data = call(server_for(), "get_node", id=n.id)
    assert count_tokens(text) <= 400 and data["items"][0].get("cut")


# ---- L0 briefing (section 6) ---------------------------------------------------------------------------------------
def test_briefing_contents_and_status_rule(make_project, work, monkeypatch):
    p, task, comp = bulk_project(make_project, work, 0)
    p.add_node(mk("Failure", "Retry storm", "Retries hammered the API.", tried="loop", symptom="429s", severity="critical"))
    p.add_node(mk("Failure", "Guessed failure", "Maybe flaky.", status="inferred", tried="?", symptom="?"))
    p.add_node(mk("Constraint", "No network", "Never call the network.", rule="no network calls"))
    p.add_node(mk("Constraint", "Guessed rule", "Perhaps avoid x.", status="inferred", rule="avoid x"))
    monkeypatch.chdir(work)
    text, data = call(server_for(), "get_briefing")
    assert count_tokens(text) <= 600 and data["tokens"] == count_tokens(text)
    joined = "\n".join(data["items"])
    assert "Ship the demo" in joined and "Fix login flow" in joined and "Add token refresh" in joined
    assert "Retry storm" in joined and "no network calls" in joined
    assert "Guessed" not in joined and "avoid x" not in joined  # inferred never reaches L0
    assert data["items"][0].startswith("Goal")


def test_briefing_drops_from_the_bottom_never_the_goal(make_project, work, monkeypatch):
    p, task, comp = bulk_project(make_project, work, 0)
    for i in range(40):
        p.add_node(mk("Constraint", f"Constraint number {i}", LONG, rule=f"rule {i} " + LONG[:150]))
    for i in range(8):
        p.add_node(mk("Failure", f"Failure number {i}", LONG, tried="a", symptom="b"))
    s = mk("Session", "Handoff", "Done things.", done=["a"], in_progress=["b"], next_step="c", gotchas=["d"])
    p.add_node(s)
    monkeypatch.chdir(work)
    text, data = call(server_for(), "get_briefing")
    items = data["items"]
    assert count_tokens(text) <= 600
    assert items[0].startswith("Goal") and any(i.startswith("Task") for i in items)
    kinds = [i.split(":")[0] for i in items]
    assert "Last session" not in kinds and "Avoid" not in kinds  # lowest priorities went first
    assert sum(1 for k in kinds if k == "Avoid") <= 5


def test_last_handoff_is_capped_at_150_tokens(make_project, work, monkeypatch):
    p, *_ = bulk_project(make_project, work, 0)
    p.add_node(mk("Session", "Handoff", "Done.", done=[LONG] * 6, in_progress=[LONG] * 6, next_step=LONG, gotchas=[LONG] * 6))
    monkeypatch.chdir(work)
    _, data = call(server_for(), "get_briefing")
    handoff = [i for i in data["items"] if i.startswith("Last session")]
    assert handoff and count_tokens(handoff[0]) <= 150


# ---- search ------------------------------------------------------------------------------------------------------------
def test_search_finds_relevant_labels_inferred_and_hides_superseded(make_project, work, monkeypatch):
    p, *_ = bulk_project(make_project, work, 0)
    old = mk("Decision", "Use Redis cache", "Redis caches session lookups.", choice="redis", reason="speed")
    guess = mk("Decision", "Probably use Kafka", "Kafka for event streaming.", status="inferred", choice="k", reason="r")
    p.add_node(old)
    p.add_node(guess)
    new = mk("Decision", "Use Memcached", "Memcached caches session lookups.", choice="memcached", reason="simple")
    p.supersede(old.id, new)
    monkeypatch.chdir(work)
    server = server_for()
    _, data = call(server, "search", query="kafka event streaming")
    assert data["items"][0]["id"] == guess.id and data["items"][0]["title"].startswith("[inferred]")
    _, data = call(server, "search", query="session lookups cache")
    ids = [i["id"] for i in data["items"]]
    assert new.id in ids and old.id not in ids
    _, data = call(server, "search", query="session lookups cache", include_history=True)
    assert old.id in [i["id"] for i in data["items"]]
    _, data = call(server, "search", query="session lookups cache", kinds=["Failure"])
    assert data["items"] == []


# ---- check_before (failure guard) -------------------------------------------------------------------------------------------
def test_check_before_links_by_file_component_and_plan(make_project, work, monkeypatch):
    p, task, comp = bulk_project(make_project, work, 0)
    by_file = mk("Failure", "Token refresh loops", "Refresh loop locked users out.", tried="refresh in a loop", symptom="lockout")
    by_file.source_refs = [{"path": "src/billing/invoice.py"}]
    by_comp = mk("Failure", "Session cookie dropped", "Cookie lost on redirect.", tried="redirect", symptom="logged out")
    semantic = mk("Constraint", "Never use sync http client", "Synchronous http clients block the event loop.", rule="no sync http")
    p.add_node(by_file)
    p.add_node(by_comp, edges=[Edge("", comp.id, "TOUCHES")])
    p.add_node(semantic)
    monkeypatch.chdir(work)
    server = server_for()
    _, d = call(server, "check_before", plan="edit invoice rendering", files=["src/billing/invoice.py"])
    assert by_file.id in [i["id"] for i in d["items"]]
    _, d = call(server, "check_before", plan="tweak login", files=["src/auth/login.py"])
    assert by_comp.id in [i["id"] for i in d["items"]]
    _, d = call(server, "check_before", plan="use a synchronous http client in the event loop")
    assert semantic.id in [i["id"] for i in d["items"]]
    text, d = call(server, "check_before", plan="rename a css class", files=["web/style.css"])
    assert d.get("no_known_issues") is True and not d.get("items") and count_tokens(text) <= 40


# ---- writes: confirm vs auto -----------------------------------------------------------------------------------------------------
def test_confirm_mode_queues_then_human_approves(make_project, work, monkeypatch):
    p, *_ = bulk_project(make_project, work, 0)
    monkeypatch.chdir(work)
    server = server_for()
    before = p.counts()["nodes"]
    _, d = call(server, "record_decision", title="Use SQLite", choice="SQLite", reason="boring and local",
                alternatives=["postgres"], files=["src/db.py"])
    assert d["queued"] is True and p.counts()["nodes"] == before
    assert (p.dir / "pending" / f"{d['id']}.json").exists()
    assert p.pending_count() == 1
    p.approve_pending(d["id"])
    node = p.get_node(d["id"])
    assert node and node.status == "confirmed" and node.source_tool == "claude-code"
    assert node.source_refs == [{"path": "src/db.py"}] and p.pending_count() == 0
    _, d2 = call(server, "record_failure", title="Bad idea", tried="x", symptom="y")
    p.reject_pending(d2["id"])
    assert p.get_node(d2["id"]) is None and p.pending_count() == 0


def test_auto_mode_writes_immediately_and_supports_supersede_and_constraint(make_project, work, monkeypatch):
    p, *_ = bulk_project(make_project, work, 0)
    p.set_mode("auto")
    monkeypatch.chdir(work)
    server = server_for()
    _, a = call(server, "record_decision", title="Use SQLite", choice="SQLite", reason="simple")
    assert a["queued"] is False and p.get_node(a["id"])
    _, b = call(server, "record_decision", title="Use Postgres", choice="Postgres", reason="scale", supersedes=a["id"])
    assert p.get_node(a["id"]).superseded_by == b["id"]
    _, c = call(server, "record_decision", title="No network", choice="No network calls", reason="local only", kind="constraint")
    assert p.get_node(c["id"]).type == "Constraint"
    _, bad = call(server, "record_decision", title="Orphan", choice="x", reason="y", supersedes="dec_2026-01-01_ffff")
    assert "error" in bad


def test_update_task_creates_then_updates_same_node(make_project, work, monkeypatch):
    p, task, comp = bulk_project(make_project, work, 0)
    p.set_mode("auto")
    monkeypatch.chdir(work)
    server = server_for()
    _, a = call(server, "update_task", title="Write docs", state="todo", next_step="outline")
    _, b = call(server, "update_task", title="write docs", state="doing", next_step="draft")
    assert a["id"] == b["id"]
    assert p.get_node(a["id"]).extra["state"] == "doing"
    _, bad = call(server, "update_task", title="Write docs", state="finished")
    assert "error" in bad


def test_end_session_writes_handoff_and_regenerates_brief(make_project, work, monkeypatch):
    p, *_ = bulk_project(make_project, work, 0)
    p.set_mode("auto")
    monkeypatch.chdir(work)
    _, d = call(server_for(), "end_session", done=["wired the server"], in_progress=["caps"], next_step="write P3", gotchas=["windows paths"])
    assert p.get_node(d["id"]).type == "Session"
    brief = (work / ".brain" / "BRIEF.md").read_text(encoding="utf-8")
    assert "write P3" in brief and (p.dir / "BRIEF.md").read_text(encoding="utf-8") == brief
    _, g = call(server_for(), "get_briefing")
    assert any("write P3" in i for i in g["items"])


def test_secrets_never_reach_pending_or_store(make_project, work, monkeypatch):
    p, *_ = bulk_project(make_project, work, 0)
    monkeypatch.chdir(work)
    fake = "ghp_" + "a1B2c3D4e5F6g7H8i9J0k1L2m3N4o5P6q7R8"
    _, d = call(server_for(), "record_failure", title="Leaked token", tried=f"used token={fake} in the deploy script for uploads",
                symptom="the upload step failed with an authorization error after rotating credentials")
    text = (p.dir / "pending" / f"{d['id']}.json").read_text(encoding="utf-8")
    assert fake not in text and "[redacted]" in text


# ---- isolation across projects (R3) -----------------------------------------------------------------------------------------------------
def test_tools_never_cross_projects(make_project, tmp_path):
    a_dir, b_dir = tmp_path / "a", tmp_path / "b"
    a_dir.mkdir(), b_dir.mkdir()
    pa, *_ = bulk_project(make_project, a_dir, 0)
    pb = make_project(b_dir, "beta")
    secret = mk("Decision", "Beta only decision", "Beta uses graphql for everything.", choice="graphql", reason="x")
    pb.add_node(secret)
    sa = server_for("demo")
    for q in ("beta graphql", "beta only decision", "../beta", "' OR 1=1 --"):
        _, d = call(sa, "search", query=q)
        assert secret.id not in json.dumps(d)
    _, d = call(sa, "get_node", id=secret.id)
    assert d.get("error") == "not_found"
    _, d = call(sa, "check_before", plan="beta graphql")
    assert secret.id not in json.dumps(d)


def test_router_follows_the_marker(make_project, tmp_path, monkeypatch):
    a_dir, b_dir = tmp_path / "a", tmp_path / "b"
    a_dir.mkdir(), b_dir.mkdir()
    make_project(a_dir, "alpha")
    make_project(b_dir, "beta")
    server = server_for()
    monkeypatch.chdir(a_dir)
    assert call(server, "status")[1]["project"] == "alpha"
    monkeypatch.chdir(b_dir)
    assert call(server, "status")[1]["project"] == "beta"


# ---- end to end over real stdio -----------------------------------------------------------------------------------------------------------
def test_real_stdio_server_roundtrip(make_project, work, home):
    p, *_ = bulk_project(make_project, work, 0)
    from mcp import ClientSession, StdioServerParameters
    from mcp.client.stdio import stdio_client

    params = StdioServerParameters(command=sys.executable, args=["-m", "brain", "mcp"], cwd=str(work),
                                   env={**__import__("os").environ, "BRAIN_HOME": str(home)})

    async def run():
        async with stdio_client(params) as (r, w):
            async with ClientSession(r, w) as session:
                await session.initialize()
                tools = await session.list_tools()
                res = await session.call_tool("get_briefing", {})
                return {t.name for t in tools.tools}, res.content[0].text

    names, text = asyncio.run(asyncio.wait_for(run(), 60))
    assert names == set(TOOL_NAMES)
    assert "Ship the demo" in json.loads(text)["items"][0]
