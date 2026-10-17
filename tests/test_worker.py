"""P5 tests: background worker, clustering, doctor."""
import json
import os
import threading
import time
from datetime import datetime, timedelta, timezone
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path

import pytest

from brain import baseline, checks, cli, review, tools, worker
from brain.errors import RuleRefused
from brain.models import Edge
from brain.ollama import OllamaClient
from brain.server import Router, create_server
from brain.tokens import count_tokens
from brain.vectors import HashEmbedder

from sample_project import build as build_sample
from test_mcp import bulk_project, call, mk

NOW = datetime.now(timezone.utc).replace(microsecond=0)


def note(p, node) -> Path:
    return p.dir / "notes" / node.type.lower() / f"{node.id}.md"


def state(p) -> dict:
    return json.loads((p.dir / "worker_state.json").read_text(encoding="utf-8"))


def snap(p) -> dict:
    """Everything the worker could change, except its own bookkeeping and the log."""
    skip = {"worker_state.json", "maintenance.log"}
    return {str(f.relative_to(p.dir)): f.read_bytes() for f in p.dir.rglob("*")
            if f.is_file() and "vectors" not in f.parts and f.name not in skip and not f.name.endswith(".tmp")}


def grouped_project(make_project, folder, groups=3, size=4):
    """`groups` well-separated clusters: a component plus `size` decisions touching it."""
    p = make_project(folder)
    items, comps = [], []
    for g in range(groups):
        comp = mk("Component", f"Module {g}", f"Module {g} owns area{g}", paths=[f"src/m{g}"])
        items.append((comp, []))
        comps.append(comp)
        for i in range(size):
            items.append((mk("Decision", f"Group{g} decision {i} word{g}x", f"area{g} detail {i} about topic{g}",
                             choice=f"c{g}{i}", reason="r"), [Edge("", comp.id, "TOUCHES")]))
    p.add_many(items)
    return p, comps


# ---- embeddings and Ollama ----------------------------------------------------------------------------------
class FakeOllama(BaseHTTPRequestHandler):
    embedder = HashEmbedder(8)

    def log_message(self, *a):
        pass

    def _json(self, obj):
        data = json.dumps(obj).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def do_GET(self):
        if self.path == "/api/tags":
            self._json({"models": [{"name": "nomic-embed-text:latest"}, {"name": "tiny:latest"}]})
        else:
            self.send_error(404)

    def do_POST(self):
        body = json.loads(self.rfile.read(int(self.headers.get("Content-Length", 0))))
        if self.path == "/api/embed":
            inputs = body["input"] if isinstance(body["input"], list) else [body["input"]]
            self._json({"embeddings": [self.embedder.embed(t) for t in inputs]})
        elif self.path == "/api/generate":
            self._json({"response": json.dumps({"title": "LLM cluster title", "line": "LLM one-line summary"})})
        else:
            self.send_error(404)


@pytest.fixture
def ollama(monkeypatch):
    monkeypatch.delenv("BRAIN_NO_OLLAMA", raising=False)
    server = HTTPServer(("127.0.0.1", 0), FakeOllama)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    yield server
    server.server_close()


def test_embed_job_fills_missing_vectors(make_project, work):
    p, _ = grouped_project(make_project, work, 1)
    ids = [n.id for n in p.list_nodes()]
    p.vectors.delete(ids[0])
    assert p.vectors.count() == len(ids) - 1
    assert worker.maintain(p, now=NOW)["embedded"] == 1
    assert p.vectors.count() == len(ids)


def test_ollama_is_used_when_present_and_search_degrades_when_it_vanishes(make_project, work, ollama):
    p, _ = grouped_project(make_project, work, 2)
    p.set_ollama(port=ollama.server_address[1], llm_model="tiny")
    r = worker.maintain(p, now=NOW)
    assert r["embedder"] == "ollama" and p.embedder.dim == 8 and p.vectors.count() == p.counts()["nodes"]
    assert p.search_vectors("area1 detail", 3)
    cards = json.loads((p.dir / "clusters.json").read_text(encoding="utf-8"))
    assert cards and all(c["title"] == "LLM cluster title" for c in cards)
    ollama.shutdown()
    ollama.server_close()
    assert p.search_vectors("area1 detail", 3) == []                       # semantic part degrades, no exception
    assert json.loads(tools.search(p, "area1 detail"))["items"]            # keyword ranking still answers


def test_ollama_is_off_when_unreachable_or_disabled(make_project, work, monkeypatch):
    p, _ = grouped_project(make_project, work, 1)
    assert worker.maintain(p, now=NOW)["embedder"] == "hash"
    monkeypatch.delenv("BRAIN_NO_OLLAMA")
    p.set_ollama(port=1)  # nothing listens here
    assert worker.maintain(p, now=NOW + timedelta(days=1))["embedder"] == "hash"


@pytest.mark.parametrize("host", ["example.com", "192.168.1.5", "0.0.0.0", "10.0.0.2"])
def test_ollama_client_refuses_anything_but_loopback(host):
    with pytest.raises(RuleRefused):
        OllamaClient(host=host, port=11434)


@pytest.mark.parametrize("host", ["127.0.0.1", "localhost", "::1"])
def test_ollama_client_accepts_loopback(host):
    OllamaClient(host=host, port=11434)


# ---- clustering --------------------------------------------------------------------------------------------------
def test_clusters_group_related_nodes_and_leave_small_groups_alone(make_project, work, monkeypatch):
    p, comps = grouped_project(make_project, work, 3, 4)
    lone_comp = mk("Component", "Lonely", "Lonely component", paths=["src/lonely"])
    lone = mk("Decision", "Lonely decision", "A decision nobody connects", choice="x", reason="y")
    p.add_many([(lone_comp, []), (lone, [Edge("", lone_comp.id, "TOUCHES")])])
    r = worker.maintain(p, now=NOW)
    assert r["clusters"]["total"] == 3 and r["clusters"]["recomputed"] == 3
    by_group = []
    for comp in comps:
        members = {comp.id} | {n.id for n in p.list_nodes(types=["Decision"]) if f"area{comp.title[-1]}" in n.summary}
        ids = {p.get_node(i).cluster_id for i in members}
        assert len(ids) == 1 and None not in ids
        by_group.append(ids.pop())
    assert len(set(by_group)) == 3
    assert p.get_node(lone.id).cluster_id is None and p.get_node(lone_comp.id).cluster_id is None  # under 3 nodes
    cards = json.loads((p.dir / "clusters.json").read_text(encoding="utf-8"))
    assert len(cards) == 3
    for c in cards:
        assert len(c["title"].split()) <= 12 and count_tokens(json.dumps(c)) <= 100 and c["size"] == 5
    monkeypatch.chdir(work)
    server = create_server(Router())
    _, listed = call(server, "list_clusters")
    assert len(listed["items"]) == 3
    _, one = call(server, "get_cluster", cluster_id=by_group[0])
    assert len(one["items"]) == 5


def test_only_changed_clusters_are_recomputed(make_project, work):
    p, comps = grouped_project(make_project, work, 3, 4)
    assert worker.maintain(p, now=NOW)["clusters"]["recomputed"] == 3
    before_state = state(p)
    mtimes = {n.id: note(p, n).stat().st_mtime_ns for n in p.list_nodes()}
    assert worker.maintain(p, now=NOW)["clusters"]["recomputed"] == 0
    target = next(n for n in p.list_nodes(types=["Decision"]) if n.title.startswith("Group0"))
    target.summary = "area0 changed wording entirely"
    p.update_node(target)
    mtimes[target.id] = note(p, target).stat().st_mtime_ns
    assert worker.maintain(p, now=NOW)["clusters"]["recomputed"] == 1
    after = state(p)
    touched = after["assign"][target.id]
    for cid, info in before_state["clusters"].items():
        if cid != before_state["assign"][target.id]:
            assert after["clusters"][cid]["generated_at"] == info["generated_at"]  # other cards untouched
    for n in p.list_nodes():
        if after["assign"].get(n.id) != touched:
            assert note(p, n).stat().st_mtime_ns == mtimes[n.id], n.title  # other clusters' files not rewritten


def test_maintenance_is_idempotent(make_project, work):
    p, _ = grouped_project(make_project, work, 3, 4)
    p.add_node(mk("Task", "Write docs", "Write the documentation", state="todo"))
    worker.maintain(p, now=NOW)
    first = snap(p)
    r = worker.maintain(p, now=NOW)
    assert snap(p) == first
    assert r["clusters"]["recomputed"] == 0 and r["merged"] == 0 and r["decayed"] == 0 and r["archived"] == 0


def test_brief_is_regenerated(make_project, work):
    p, _ = grouped_project(make_project, work, 1)
    worker.maintain(p, now=NOW)
    assert (p.dir / "BRIEF.md").exists()
    (p.dir / "BRIEF.md").unlink()
    worker.maintain(p, now=NOW)
    assert (p.dir / "BRIEF.md").exists()


def test_worker_only_runs_on_active_projects(make_project, work):
    p, _ = grouped_project(make_project, work, 1)
    p.set_state("paused")
    before = snap(p)
    assert "skipped" in worker.maintain(p, now=NOW)
    assert snap(p) == before
    (work.parent / "other").mkdir()
    q = make_project(work.parent / "other", name="second", activate=False)
    assert q.state == "onboarding" and "skipped" in worker.maintain(q, now=NOW)


# ---- dedupe -------------------------------------------------------------------------------------------------------------
def test_duplicates_merge_unless_a_confirmed_node_is_involved(make_project, work):
    p = make_project(work)
    t1 = mk("Task", "Write the docs", "Write the docs for the public api", status="scanned", state="todo")
    t2 = mk("Task", "Write the docs", "Write the docs for the public api", status="scanned", state="todo")
    d1 = mk("Decision", "Use Redis cache", "Redis caches session lookups for speed", choice="r", reason="s")
    d2 = mk("Decision", "Use Redis cache", "Redis caches session lookups for speed", choice="r", reason="s")
    d3 = mk("Decision", "Pick queue library", "A durable queue library for background jobs", choice="q", reason="s")
    d4 = mk("Decision", "Pick queue library", "A durable queue library for background jobs", choice="q", reason="s")
    f = mk("Failure", "Write the docs", "Write the docs for the public api", status="scanned", tried="x", symptom="y")
    p.add_many([(n, []) for n in (t1, t2, d1, d2, d3, d4, f)])
    r = worker.maintain(p, now=NOW)
    assert r["merged"] == 1 and r["proposed"] == 2
    current = {n.id for n in p.list_nodes()}
    gone = ({t1.id, t2.id} - current)
    assert len(gone) == 1 and {d1.id, d2.id, d3.id, d4.id, f.id} <= current  # different type never merges
    dropped = p.get_node(gone.pop())
    assert dropped.valid_until and dropped.superseded_by in current and note(p, dropped).exists()
    assert dropped.id in (p.dir / "maintenance.log").read_text(encoding="utf-8")
    proposals = [i for i in review.list_items(p) if i["source"] == "proposal"]
    assert len(proposals) == 2
    review.approve(p, proposals[0]["id"])
    review.reject(p, proposals[1]["id"])
    after = {n.id for n in p.list_nodes()}
    pair_a, pair_b = ({d1.id, d2.id}, {d3.id, d4.id})
    assert sorted(len(x & after) for x in (pair_a, pair_b)) == [1, 2]
    again = worker.maintain(p, now=NOW)
    assert again["proposed"] == 0 and again["merged"] == 0  # a rejected pair is not proposed again


# ---- decay and archive ------------------------------------------------------------------------------------------------------
def test_decay_is_two_percent_a_week_unless_accessed(make_project, work):
    p, _ = grouped_project(make_project, work, 1, 3)
    worker.maintain(p, now=NOW)
    accessed, plain = [n for n in p.list_nodes(types=["Decision"])][:2]
    tools.get_node(p, accessed.id)
    later = NOW + timedelta(days=22)  # three full weeks
    r = worker.maintain(p, now=later)
    assert r["decayed"] >= 1
    assert p.get_node(plain.id).importance == pytest.approx(0.5 * 0.98 ** 3, rel=1e-6)
    assert p.get_node(accessed.id).importance == pytest.approx(0.5)
    assert worker.maintain(p, now=later)["decayed"] == 0
    assert p.get_node(plain.id).importance == pytest.approx(0.5 * 0.98 ** 3, rel=1e-6)


def test_archive_folds_unconfirmed_low_importance_nodes_and_keeps_the_rest(make_project, work):
    p = make_project(work)
    old = "2026-01-01T00:00:00Z"
    chores = []
    for i in range(4):
        n = mk("Task", f"Old chore {i}", f"Chore number {i} nobody needs", status="scanned", state="todo")
        n.importance, n.created_at, n.valid_from = 0.05, old, old
        chores.append(n)
    confirmed = mk("Task", "Old confirmed", "A confirmed but unloved task", state="todo")
    confirmed.importance, confirmed.created_at, confirmed.valid_from = 0.05, old, old
    fresh = mk("Task", "Fresh small thing", "Brand new and unimportant", status="scanned", state="todo")
    fresh.importance = 0.05
    p.add_many([(n, []) for n in (*chores, confirmed, fresh)])
    r = worker.maintain(p, now=NOW)
    assert r["archived"] == 4
    summaries = [n for n in p.list_nodes() if n.title.startswith("Archived:")]
    assert len(summaries) == 1 and summaries[0].status == "inferred"  # inferred: never reaches L0
    for c in chores:
        node = p.get_node(c.id)
        assert node.valid_until and node.superseded_by == summaries[0].id and note(p, node).exists()
    current = {n.id for n in p.list_nodes()}
    assert confirmed.id in current and fresh.id in current  # confirmed never archived; fresh is too young
    counts = p.counts()
    p.rebuild()
    assert p.counts() == counts  # the archive survives a rebuild from markdown
    assert worker.maintain(p, now=NOW)["archived"] == 0


# ---- stale, contradictions, access ------------------------------------------------------------------------------------------
def test_stale_check_flags_deleted_and_changed_sources(make_project, work):
    (work / "a.py").write_text("x = 1\n", encoding="utf-8")
    (work / "b.py").write_text("y = 1\n", encoding="utf-8")
    p = make_project(work)
    base_id, manifest = baseline.take(work)
    baseline.save(p, base_id, manifest)
    gone = mk("Failure", "Bug in a", "Bug in a.py", status="scanned", tried="x", symptom="y")
    gone.source_refs = [{"path": "a.py"}]
    edited = mk("Failure", "Bug in b", "Bug in b.py", status="scanned", tried="x", symptom="y")
    edited.source_refs = [{"path": "b.py"}]
    p.add_many([(gone, []), (edited, [])])
    (work / "a.py").unlink()
    (work / "b.py").write_text("y = 2222\n", encoding="utf-8")
    assert worker.maintain(p, now=NOW)["stale"] == 2
    flags = json.loads((p.dir / "stale.json").read_text(encoding="utf-8"))
    assert flags[gone.id]["reason"] == "deleted" and flags[edited.id]["reason"] == "changed"
    assert worker.maintain(p, now=NOW)["stale"] == 0


def seed_contradiction(p):
    comp = mk("Component", "Storage", "Storage layer", paths=["src/storage"])
    other = mk("Component", "Billing", "Billing layer", paths=["src/billing"])
    d1 = mk("Decision", "Use Postgres for storage", "Postgres is the storage engine for orders", choice="Postgres", reason="a")
    d2 = mk("Decision", "Use MongoDB for storage", "MongoDB is the storage engine for orders", choice="MongoDB", reason="b")
    unrelated = mk("Decision", "Use blue buttons", "Buttons in the checkout are blue", choice="blue", reason="c")
    elsewhere = mk("Decision", "Use MongoDB for billing", "MongoDB is the billing engine for invoices", choice="MongoDB", reason="d")
    t = lambda c: [Edge("", c.id, "TOUCHES")]
    p.add_many([(comp, []), (other, []), (d1, t(comp)), (d2, t(comp)), (unrelated, t(comp)), (elsewhere, t(other))])
    return d1, d2


def test_contradiction_check_flags_conflicting_decisions_on_one_component(make_project, work):
    p = make_project(work)
    d1, d2 = seed_contradiction(p)
    found = checks.contradictions(p)
    assert [{c["a"], c["b"]} for c in found] == [{d1.id, d2.id}]
    new = mk("Decision", "Use Postgres only", "Postgres only for orders storage", choice="Postgres", reason="e")
    p.supersede(d2.id, new)  # a superseded decision no longer conflicts
    assert checks.contradictions(p) == []


def test_access_is_logged_then_folded_into_the_nodes(make_project, work):
    p, _ = grouped_project(make_project, work, 1, 3)
    target = next(iter(p.list_nodes(types=["Decision"])))
    tools.get_node(p, target.id)
    tools.search(p, "area0 detail")
    assert (p.dir / "access.log").read_text(encoding="utf-8").strip()
    r = worker.maintain(p, now=NOW)
    node = p.get_node(target.id)
    assert r["access_folded"] >= 1 and node.access_count >= 2 and node.last_accessed
    assert not (p.dir / "access.log").exists() or not (p.dir / "access.log").read_text(encoding="utf-8").strip()
    p.set_state("paused")
    tools.get_node(p, target.id)
    assert not (p.dir / "access.log").exists() or not (p.dir / "access.log").read_text(encoding="utf-8").strip()


# ---- log ---------------------------------------------------------------------------------------------------------------------------
def test_maintenance_log_is_rotated_at_5mb(make_project, work):
    p, _ = grouped_project(make_project, work, 1)
    worker.maintain(p, now=NOW)
    (p.dir / "maintenance.log").write_text("x" * (5 * 1024 * 1024 + 10), encoding="utf-8")
    worker.maintain(p, now=NOW + timedelta(days=1))
    assert (p.dir / "maintenance.log.1").exists() and (p.dir / "maintenance.log").stat().st_size < 1024 * 1024


# ---- doctor -------------------------------------------------------------------------------------------------------------------------
def test_doctor_finds_seeded_problems_without_changing_anything(make_project, work, capsys, monkeypatch):
    (work / "a.py").write_text("x = 1\n", encoding="utf-8")
    p = make_project(work)
    base_id, manifest = baseline.take(work)
    baseline.save(p, base_id, manifest)
    d1, d2 = seed_contradiction(p)
    comp = next(n for n in p.list_nodes(types=["Component"]) if n.title == "Storage")
    stale = mk("Failure", "Bug in a", "Bug in a.py", status="scanned", tried="x", symptom="y")
    stale.source_refs = [{"path": "a.py"}]
    orphan = mk("Decision", "Lonely choice", "A choice with no links anywhere", choice="z", reason="q")
    p.add_many([(stale, [Edge("", comp.id, "TOUCHES")]), (orphan, [])])
    (work / "a.py").unlink()
    (p.dir / "clusters.json").write_text(json.dumps([{"id": "c1", "title": "Huge", "line": "word " * 300, "size": 9}]), encoding="utf-8")
    before = snap(p)
    report = checks.report(p)
    assert [s["id"] for s in report["stale"]] == [stale.id] and report["stale"][0]["reason"] == "deleted"
    assert len(report["contradictions"]) == 1
    assert [o["id"] for o in report["orphans"]] == [orphan.id]
    assert any(v["kind"] == "cluster_card" for v in report["cap_violations"])
    for section in ("stale", "contradictions", "orphans", "cap_violations"):
        assert all(item["action"] for item in report[section])
    assert snap(p) == before
    monkeypatch.chdir(work)
    assert cli.main(["doctor", "--json"]) == 0
    printed = json.loads(capsys.readouterr().out)
    assert set(printed) >= {"stale", "contradictions", "orphans", "cap_violations"} and len(printed["orphans"]) == 1


def test_project_wide_constraints_are_not_orphans(make_project, work):
    p = make_project(work)
    rule = mk("Constraint", "No network calls", "Never call the network.", rule="no network", scope="project")
    local = mk("Constraint", "Billing is read only", "Billing code is read only.", rule="read only", scope="src/billing")
    p.add_many([(rule, []), (local, [])])
    assert [o["id"] for o in checks.orphans(p)] == [local.id]  # a scoped constraint should point at its component


def test_doctor_on_a_clean_project_is_quiet(make_project, work):
    p, _ = grouped_project(make_project, work, 2, 3)
    worker.maintain(p, now=NOW)
    report = checks.report(p)
    assert report["stale"] == [] and report["orphans"] == [] and report["cap_violations"] == []


# ---- triggers -------------------------------------------------------------------------------------------------------------------------
def test_end_session_and_idle_time_trigger_maintenance(make_project, work, monkeypatch):
    p, _ = grouped_project(make_project, work, 2, 3)
    p.set_mode("auto")
    monkeypatch.chdir(work)
    router = Router()
    server = create_server(router)
    t0 = time.time()
    assert router.run_due_maintenance(now=t0 + 10_000) is False  # nothing written yet
    call(server, "end_session", done=["x"], in_progress=[], next_step="y")
    assert router.run_due_maintenance(now=t0 + 1) is False       # not due for a moment
    assert router.run_due_maintenance(now=t0 + 60) is True       # soon after end_session
    assert (p.dir / "clusters.json").exists()
    assert router.run_due_maintenance(now=t0 + 120) is False     # nothing new since
    call(server, "record_decision", title="Another choice", choice="c", reason="r")
    assert router.run_due_maintenance(now=time.time() + 10 * 60) is False   # idle window not reached
    assert router.run_due_maintenance(now=time.time() + 31 * 60) is True    # 30 minutes after the last write


def test_queued_writes_do_not_trigger_maintenance(make_project, work, monkeypatch):
    p, _ = grouped_project(make_project, work, 1)
    monkeypatch.chdir(work)
    router = Router()
    server = create_server(router)
    call(server, "record_decision", title="Waiting", choice="c", reason="r")  # confirm mode: queued only
    assert router.run_due_maintenance(now=time.time() + 10_000) is False


def test_refresh_and_maintain_commands_run_the_worker(home, tmp_path, monkeypatch, capsys):
    p = build_sample(tmp_path / "shop")
    monkeypatch.chdir(tmp_path / "shop")
    assert cli.main(["maintain", "--json"]) == 0
    out = json.loads(capsys.readouterr().out)
    assert {"embedded", "clusters", "merged", "decayed", "archived", "stale"} <= set(out)
    (p.dir / "worker_state.json").unlink()
    assert cli.main(["refresh"]) == 0
    assert (p.dir / "worker_state.json").exists()
    p.close()


@pytest.mark.slow
def test_maintenance_at_10k_nodes_and_cost_grows_with_change(make_project, work):
    p, task, comp = bulk_project(make_project, work, 10000)
    t = time.time()
    worker.maintain(p, now=NOW)
    first = time.time() - t
    node = next(n for n in p.list_nodes(types=["Failure"]))
    node.summary = "completely different words about gateway retries"
    p.update_node(node)
    t = time.time()
    r = worker.maintain(p, now=NOW)
    second = time.time() - t
    print(f"\n10k maintain: first {first:.1f}s, one changed node {second:.1f}s, recomputed {r['clusters']['recomputed']}")
    assert first < 180 and second < first / 2 and second < 30
