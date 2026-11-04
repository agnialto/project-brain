"""P6 tests: the local graph viewer (PRD section 10)."""
import http.client
import json
import re
import threading
import time
from datetime import datetime, timezone
from pathlib import Path

import pytest

from brain import brief, checks, cli, review, tools, worker
from brain.errors import ValidationError
from brain.project import Project
from brain.tokens import count_tokens
from brain.viewer import make_server

from repos import make_repo
from test_mcp import bulk_project, mk

TOKEN = "test-token-123"
STATIC = Path(__file__).parent.parent / "src" / "brain" / "viewer_static"


@pytest.fixture
def viewer(home):
    server = make_server(port=0, token=TOKEN)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    yield server
    server.shutdown()
    server.server_close()


def call(server, method, path, *, token=TOKEN, query_token=None, host=None, body=None, headers=None, raw_body=None):
    conn = http.client.HTTPConnection("127.0.0.1", server.server_address[1], timeout=15)
    h = dict(headers or {})
    if host:
        h["Host"] = host
    if token:
        h["X-Brain-Token"] = token
    data = raw_body
    if body is not None:
        data = json.dumps(body)
        h.setdefault("Content-Type", "application/json")
    if query_token:
        path += ("&" if "?" in path else "?") + "token=" + query_token
    conn.request(method, path, body=data, headers=h)
    r = conn.getresponse()
    payload = r.read()
    conn.close()
    return r.status, {k.lower(): v for k, v in r.getheaders()}, payload


def jcall(server, method, path, **kw):
    status, headers, payload = call(server, method, path, **kw)
    return status, (json.loads(payload) if payload and "json" in headers.get("content-type", "") else payload)


# ---- security (section 10: "Security and constraints") ------------------------------------------------------------------
def test_binds_to_loopback_only(viewer):
    assert viewer.server_address[0] == "127.0.0.1"


def test_page_is_static_offline_and_locked_down(viewer):
    status, headers, body = call(viewer, "GET", "/", token=None)
    assert status == 200 and b"<canvas" in body
    csp = headers["content-security-policy"]
    for directive in ("default-src 'none'", "script-src 'self'", "style-src 'self'", "connect-src 'self'", "frame-ancestors 'none'"):
        assert directive in csp
    assert "unsafe-inline" not in csp and "unsafe-eval" not in csp
    assert headers["x-content-type-options"] == "nosniff" and headers["referrer-policy"] == "no-referrer"
    for name in ("index.html", "app.js", "app.css"):
        text = (STATIC / name).read_text(encoding="utf-8")
        assert not re.search(r"https?://", text), f"{name} must not reference any external address"
    html = (STATIC / "index.html").read_text(encoding="utf-8")
    assert not re.search(r"<script(?![^>]*\bsrc=)[^>]*>\s*\S", html), "no inline scripts"
    assert "<style" not in html and not re.search(r"\sstyle=", html)
    assert call(viewer, "GET", "/static/app.js", token=None)[0] == 200
    assert call(viewer, "GET", "/static/../meta.toml", token=None)[0] in (400, 404)
    assert call(viewer, "GET", "/static/nope.js", token=None)[0] == 404


@pytest.mark.parametrize("path", ["/", "/api/projects", "/static/app.js"])
def test_foreign_host_header_is_refused_against_dns_rebinding(viewer, path):
    assert call(viewer, "GET", path, host="evil.example.com")[0] == 403
    assert call(viewer, "GET", path, host=f"evil.example.com:{viewer.server_address[1]}")[0] == 403
    assert call(viewer, "GET", path, host=f"localhost:{viewer.server_address[1]}")[0] in (200, 401)


def test_every_api_call_needs_the_token(viewer, make_project, work):
    p = make_project(work)
    assert call(viewer, "GET", "/api/projects", token=None)[0] == 401
    assert call(viewer, "GET", "/api/projects", token="wrong")[0] == 401
    assert call(viewer, "GET", "/api/projects")[0] == 200                               # header
    assert call(viewer, "GET", "/api/projects", token=None, query_token=TOKEN)[0] == 200  # query works for reads
    for path in ("/api/graph", "/api/brief", "/api/review", "/api/doctor"):
        assert call(viewer, "GET", f"{path}?project={p.id}", token=None)[0] == 401


def test_writes_need_the_header_json_and_a_same_origin_request(viewer, make_project, work):
    p = make_project(work)
    p.set_mode("confirm")
    r = tools.record_decision(p, "Use Redis", "Redis", "fast lookups")
    item = json.loads(r)["id"]
    url = f"/api/review/{item}/approve?project={p.id}"
    assert call(viewer, "POST", url, token=None, query_token=TOKEN, body={})[0] == 401      # query token is not enough
    assert call(viewer, "POST", url, body={}, headers={"Origin": "http://evil.example.com"})[0] == 403
    assert call(viewer, "POST", url, raw_body="x=1", headers={"Content-Type": "application/x-www-form-urlencoded"})[0] in (400, 415)
    assert p.pending_count() == 1
    assert call(viewer, "POST", url, body={}, headers={"Origin": f"http://127.0.0.1:{viewer.server_address[1]}"})[0] == 200
    assert p.pending_count() == 0 and p.get_node(item) is not None


def test_the_viewer_cannot_create_or_delete_projects(viewer, make_project, work):
    p = make_project(work)
    before = [r["id"] for r in jcall(viewer, "GET", "/api/projects")[1]["projects"]]
    for method, path in (("POST", "/api/projects"), ("POST", "/api/init"), ("POST", "/api/forget"),
                         ("DELETE", f"/api/projects/{p.id}"), ("POST", f"/api/projects/{p.id}/forget"),
                         ("POST", f"/api/graph?project={p.id}"), ("PUT", "/api/projects")):
        status, _, _ = call(viewer, method, path, body={})
        assert status in (404, 405), (method, path, status)
    assert [r["id"] for r in jcall(viewer, "GET", "/api/projects")[1]["projects"]] == before
    assert (work / ".brain" / "project.toml").exists()


def test_viewer_source_makes_no_outbound_connections():
    src = (Path(__file__).parent.parent / "src" / "brain" / "viewer.py").read_text(encoding="utf-8")
    # urllib.parse only splits strings; what must be absent is anything that can open a connection out
    assert not re.search(r"^\s*(import|from)\s+(http\.client|urllib\.request|urllib3|requests|httpx|aiohttp|ftplib|smtplib)\b", src, re.M)
    assert re.search(r'^HOST = "127\.0\.0\.1"$', src, re.M) and "ViewerServer((HOST, port)" in src


# ---- API ----------------------------------------------------------------------------------------------------------------------
def test_projects_endpoint_lists_registry_entries(viewer, make_project, tmp_path):
    a, b = tmp_path / "a", tmp_path / "b"
    a.mkdir(), b.mkdir()
    pa, pb = make_project(a, "alpha"), make_project(b, "beta", activate=False)
    status, data = jcall(viewer, "GET", "/api/projects")
    got = {r["name"]: r for r in data["projects"]}
    assert status == 200 and got["alpha"] == {"id": pa.id, "name": "alpha", "state": "active"}
    assert got["beta"]["state"] == "onboarding" and set(got["alpha"]) == {"id", "name", "state"}


def test_graph_payload_is_summaries_only_and_its_stats_match_brain_status(viewer, make_project, work, monkeypatch, capsys):
    p, task, comp = bulk_project(make_project, work, 60)
    old = mk("Decision", "Old plan", "The older plan for caching.", choice="a", reason="b")
    p.add_node(old)
    p.supersede(old.id, mk("Decision", "New plan", "The newer plan for caching.", choice="c", reason="d"))
    worker.maintain(p, now=datetime.now(timezone.utc))
    status, g = jcall(viewer, "GET", f"/api/graph?project={p.id}")
    assert status == 200 and len(g["nodes"]) == p.counts()["nodes"]
    ids = {n["id"] for n in g["nodes"]}
    assert all(s in ids and t in ids for s, t, _ in g["edges"]) and len(g["edges"]) == p.counts()["edges"]
    assert all("body" not in n and "refs" not in n and "source_refs" not in n for n in g["nodes"])
    assert all(1 <= n["imp"] <= 5 for n in g["nodes"])
    gone = next(n for n in g["nodes"] if n["id"] == old.id)
    assert gone["until"] and g["clusters"] and all(c in g["clusters"] for c in {n["cluster"] for n in g["nodes"] if n.get("cluster")})
    monkeypatch.chdir(work)
    assert cli.main(["status", "--json"]) == 0
    cli_status = json.loads(capsys.readouterr().out)
    for key in ("nodes", "edges", "clusters", "superseded", "pending", "l0_tokens"):
        assert g["stats"][key] == cli_status[key], key
    assert g["stats"]["superseded"] == 1 and g["stats"]["clusters"] >= 1


def test_graph_during_onboarding_shows_the_draft_and_counts_it_as_pending(viewer, home, tmp_path, monkeypatch):
    repo = make_repo(tmp_path / "tailor")
    monkeypatch.chdir(repo)
    assert cli.main(["init", "--yes", "--name", "tailor"]) == 0
    p = Project.open_from_cwd(repo)
    status, g = jcall(viewer, "GET", f"/api/graph?project={p.id}")
    drafts = [n for n in g["nodes"] if n.get("draft")]
    assert status == 200 and len(drafts) > 5 and g["project"]["state"] == "onboarding"
    assert g["stats"]["nodes"] == 0 and g["stats"]["pending"] == len(drafts)
    detail = jcall(viewer, "GET", f"/api/node/{drafts[0]['id']}?project={p.id}")[1]
    assert detail["title"] == drafts[0]["title"] and detail["draft"] is True
    p.close()


def test_projects_never_mix_in_the_viewer(viewer, make_project, tmp_path):
    a, b = tmp_path / "a", tmp_path / "b"
    a.mkdir(), b.mkdir()
    pa, pb = make_project(a, "alpha"), make_project(b, "beta")
    na, nb = mk("Decision", "Alpha only", "Alpha's own decision.", choice="x", reason="y"), mk("Decision", "Beta only", "Beta's own decision.", choice="x", reason="y")
    pa.add_node(na)
    pb.add_node(nb)
    ga = jcall(viewer, "GET", f"/api/graph?project={pa.id}")[1]
    assert {n["id"] for n in ga["nodes"]} == {na.id}
    assert jcall(viewer, "GET", f"/api/node/{nb.id}?project={pa.id}")[0] == 404
    assert jcall(viewer, "GET", f"/api/graph?project=nope")[0] == 404
    for bad in ("../beta", "..%2F..%2Fregistry.db", "alpha;DROP", ""):
        assert jcall(viewer, "GET", f"/api/graph?project={bad}")[0] in (400, 404)


def test_node_detail_has_references_links_and_the_supersession_chain(viewer, make_project, work):
    p = make_project(work)
    comp = mk("Component", "Payments", "Payment module.", paths=["src/pay"])
    first = mk("Decision", "Provider A", "Use provider A.", choice="A", reason="simple")
    first.source_refs = [{"path": "docs/adr-1.md", "commit": "abc1234", "lines": "3-9"}]
    p.add_many([(comp, []), (first, [Edge_("TOUCHES", comp.id)])])
    second = mk("Decision", "Provider B", "Use provider B.", choice="B", reason="cheaper")
    p.supersede(first.id, second, [Edge_("TOUCHES", comp.id)])
    third = mk("Decision", "Provider C", "Use provider C.", choice="C", reason="faster")
    p.supersede(second.id, third)
    d = jcall(viewer, "GET", f"/api/node/{second.id}?project={p.id}")[1]
    assert d["id"] == second.id and d["body"] == "" and d["until"]
    assert [x["id"] for x in d["chain"]["replaces"]] == [first.id] and [x["id"] for x in d["chain"]["replaced_by"]] == [third.id]
    assert any(l["id"] == comp.id and l["type"] == "TOUCHES" and l["dir"] == "out" for l in d["links"])
    ref = jcall(viewer, "GET", f"/api/node/{first.id}?project={p.id}")[1]["refs"]
    assert ref == ["docs/adr-1.md@abc1234:3-9"]
    assert jcall(viewer, "GET", f"/api/node/dec_2026-01-01_ffff?project={p.id}")[0] == 404
    assert jcall(viewer, "GET", f"/api/node/..%2Fmeta?project={p.id}")[0] in (400, 404)


def Edge_(type_, dst):
    from brain.models import Edge
    return Edge("", dst, type_)


def test_brief_endpoint_is_exactly_what_the_agent_gets(viewer, make_project, work):
    p, *_ = bulk_project(make_project, work, 30)
    status, b = jcall(viewer, "GET", f"/api/brief?project={p.id}")
    text, kept, _ = brief.build_l0(p, 600)
    assert status == 200 and b["lines"] == kept and b["text"] == "\n".join(kept)
    assert b["tokens"] == count_tokens(text) <= b["cap"] == 600 and b["raw"] == text


def test_doctor_endpoint_matches_the_checks(viewer, make_project, work):
    p, *_ = bulk_project(make_project, work, 20)
    status, d = jcall(viewer, "GET", f"/api/doctor?project={p.id}")
    expected = checks.report(p)
    assert status == 200 and set(d) >= {"stale", "contradictions", "orphans", "cap_violations", "merge_proposals"}
    assert d["orphans"] == expected["orphans"] and d["contradictions"] == expected["contradictions"]


# ---- review: the same effect as `brain review` ------------------------------------------------------------------------------
def _queue_two(make_project, folder, name):
    p = make_project(folder, name)
    p.set_mode("confirm")
    for args in (("Use Redis", "Redis", "fast lookups"), ("Use Kafka", "Kafka", "event streaming")):
        tools.record_decision(p, *args)
    tools.record_failure(p, "Retry storm", "retry loop", "API rate limited")
    return p


def _shape(p):
    return sorted((n.type, n.title, n.status) for n in p.list_nodes()), p.pending_count()


def test_review_in_the_viewer_equals_review_in_the_library(viewer, make_project, tmp_path):
    a, b = tmp_path / "a", tmp_path / "b"
    a.mkdir(), b.mkdir()
    via_viewer, via_library = _queue_two(make_project, a, "v"), _queue_two(make_project, b, "l")
    items = jcall(viewer, "GET", f"/api/review?project={via_viewer.id}")[1]["items"]
    by_title = {i["title"]: i for i in items}
    assert len(items) == 3 and {i["source"] for i in items} == {"pending"}
    base = f"project={via_viewer.id}"
    assert jcall(viewer, "POST", f"/api/review/{by_title['Use Redis']['id']}/edit?{base}", body={"title": "Use Redis cache"})[0] == 200
    assert jcall(viewer, "POST", f"/api/review/{by_title['Use Redis']['id']}/approve?{base}", body={})[0] == 200
    assert jcall(viewer, "POST", f"/api/review/{by_title['Use Kafka']['id']}/reject?{base}", body={})[0] == 200
    lib = {i["title"]: i for i in review.list_items(via_library)}
    review.edit(via_library, lib["Use Redis"]["id"], title="Use Redis cache")
    review.approve(via_library, lib["Use Redis"]["id"])
    review.reject(via_library, lib["Use Kafka"]["id"])
    assert _shape(via_viewer) == _shape(via_library)
    assert (("Decision", "Use Redis cache", "confirmed") in _shape(via_viewer)[0]) and _shape(via_viewer)[1] == 1


def test_onboarding_draft_can_be_decided_in_the_viewer(viewer, home, tmp_path, monkeypatch):
    from brain import staging

    repo = make_repo(tmp_path / "tailor")
    monkeypatch.chdir(repo)
    cli.main(["init", "--yes", "--name", "tailor"])
    p = Project.open_from_cwd(repo)
    items = jcall(viewer, "GET", f"/api/review?project={p.id}")[1]["items"]
    assert len(items) > 5 and all(i["source"] == "staging" for i in items)
    for i in items:
        assert jcall(viewer, "POST", f"/api/review/{i['id']}/approve?project={p.id}", body={})[0] == 200
    assert staging.undecided(p) == []
    assert staging.commit(p)["committed"] == len(items)
    p.close()


def test_review_ids_cannot_escape_the_store(viewer, make_project, work):
    p = make_project(work)
    before = (p.dir / "meta.toml").read_bytes()
    for bad in ("..%2F..%2Fmeta", "..%5C..%5Cmeta", "%2e%2e%2fmeta", "dec_2026-01-01_zz%00", "a" * 300):
        status, _ = jcall(viewer, "POST", f"/api/review/{bad}/approve?project={p.id}", body={})
        assert status in (400, 404), bad
    assert jcall(viewer, "POST", f"/api/review/dec_2026-01-01_ffff/approve?project={p.id}", body={})[0] == 404
    assert (p.dir / "meta.toml").read_bytes() == before


def test_review_edit_is_validated(viewer, make_project, work):
    p = make_project(work)
    p.set_mode("confirm")
    item = json.loads(tools.record_decision(p, "Use Redis", "Redis", "fast lookups"))["id"]
    status, data = jcall(viewer, "POST", f"/api/review/{item}/edit?project={p.id}", body={"summary": "x" * 301})
    assert status == 400 and "error" in data
    assert review.list_items(p)[0]["title"] == "Use Redis"
    assert jcall(viewer, "POST", f"/api/review/{item}/edit?project={p.id}", raw_body="{not json", headers={"Content-Type": "application/json"})[0] == 400


def test_paused_project_refuses_approval_with_a_clear_error(viewer, make_project, work):
    p = make_project(work)
    p.set_mode("confirm")
    item = json.loads(tools.record_decision(p, "Use Redis", "Redis", "fast"))["id"]
    p.set_state("paused")
    status, data = jcall(viewer, "POST", f"/api/review/{item}/approve?project={p.id}", body={})
    assert status == 409 and "paused" in data["error"] and p.pending_count() == 1


# ---- performance and the command ---------------------------------------------------------------------------------------------
def test_500_node_graph_is_served_quickly(viewer, make_project, work):
    p, *_ = bulk_project(make_project, work, 500)
    start = time.time()
    status, g = jcall(viewer, "GET", f"/api/graph?project={p.id}")
    elapsed = time.time() - start
    assert status == 200 and len(g["nodes"]) >= 500 and elapsed < 1.0, elapsed


def test_view_command_refuses_without_a_registry_and_creates_nothing(home, work, monkeypatch):
    monkeypatch.chdir(work)
    assert cli.main(["view", "--no-serve"]) == 1
    assert list(work.iterdir()) == [] and not home.exists()


def test_view_command_prints_a_tokened_loopback_url(home, make_project, work, monkeypatch, capsys):
    make_project(work)
    monkeypatch.chdir(work)
    assert cli.main(["view", "--no-serve"]) == 0
    out = capsys.readouterr().out
    assert re.search(r"http://127\.0\.0\.1:\d+/#token=[\w-]{20,}", out)


def test_version_signal_changes_when_the_project_changes(viewer, make_project, work):
    p, task, comp = bulk_project(make_project, work, 5)
    status, first = jcall(viewer, "GET", f"/api/version?project={p.id}")
    assert status == 200 and first["version"]
    assert jcall(viewer, "GET", f"/api/version?project={p.id}")[1] == first  # nothing changed: same signal
    p.add_node(mk("Decision", "Another", "A new decision for the signal.", choice="a", reason="b"))
    assert jcall(viewer, "GET", f"/api/version?project={p.id}")[1] != first
    assert jcall(viewer, "GET", "/api/version?project=nope")[0] in (400, 404)


def test_static_scripts_are_syntactically_valid():
    import shutil
    import subprocess

    node = shutil.which("node")
    if node is None:
        pytest.skip("node is not installed")
    for name in ("app.js", "shell.js"):
        done = subprocess.run([node, "--check", str(STATIC / name)], capture_output=True, text=True)
        assert done.returncode == 0, f"{name}: {done.stderr}"
