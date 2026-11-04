"""Local graph viewer (PRD section 10): one static page plus a small JSON API, served from this process.

Security, in the order a request meets it:
- the socket is bound to 127.0.0.1 only;
- the Host header must name this machine (stops DNS rebinding);
- every /api call needs the random token; writes need it in a header (a cross-site form cannot set one),
  a JSON body, and, when the browser sends one, a same-origin Origin;
- every response carries a strict content-security policy: same-origin scripts and styles, nothing external.
The viewer is read-only apart from the review endpoints. It cannot create or delete projects (R2).
"""
import hmac
import json
import re
import secrets
import socket
import sys
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, unquote, urlsplit

from brain import brief, checks, refresh, review, staging, summary
from brain.errors import BrainError, StateError, UserError
from brain.marker import MARKER_DIR, MARKER_FILE
from brain.paths import brain_home
from brain.project import Project
from brain.registry import Registry
from brain.tokens import count_tokens

HOST = "127.0.0.1"
def resolve_static_dir(module_dir: Path, meipass: str | None) -> Path:
    """Next to this module normally; inside the PyInstaller bundle when frozen."""
    direct = Path(module_dir) / "viewer_static"
    if direct.is_dir() or not meipass:
        return direct
    return Path(meipass) / "brain" / "viewer_static"


STATIC_DIR = resolve_static_dir(Path(__file__).parent, getattr(sys, "_MEIPASS", None))
STATIC_FILES = {
    "index.html": "text/html; charset=utf-8",
    "app.js": "application/javascript; charset=utf-8",
    "app.css": "text/css; charset=utf-8",
    "shell.js": "application/javascript; charset=utf-8",
}
CSP = ("default-src 'none'; script-src 'self'; style-src 'self'; img-src 'self' data:; connect-src 'self'; "
       "base-uri 'none'; form-action 'none'; frame-ancestors 'none'")
SECURITY_HEADERS = {
    "Content-Security-Policy": CSP,
    "X-Content-Type-Options": "nosniff",
    "Referrer-Policy": "no-referrer",
    "X-Frame-Options": "DENY",
    "Cross-Origin-Resource-Policy": "same-origin",
    "Cache-Control": "no-store",
}
PROJECT_ID_RE = re.compile(r"^[A-Za-z0-9_.-]{1,80}$")
ITEM_ID_RE = re.compile(r"^(?:[a-z]+_\d{4}-\d{2}-\d{2}_[0-9a-f]{4,}|mrg_[0-9a-f]{8})$")
MAX_BODY = 64 * 1024
MAX_CHAIN = 20


class _HttpError(Exception):
    def __init__(self, status: int, message: str):
        super().__init__(message)
        self.status, self.message = status, message


def _imp(importance: float) -> int:
    return max(1, min(5, int(importance * 5 + 0.5)))


def _summary_node(n, stale: dict, draft: bool = False, decision: str | None = None) -> dict:
    d = {"id": n.id, "type": n.type, "title": n.title, "summary": n.summary, "status": n.status,
         "imp": _imp(n.importance), "from": n.valid_from[:10]}
    if n.valid_until:
        d["until"] = n.valid_until[:10]
    if n.cluster_id:
        d["cluster"] = n.cluster_id
    for key, out in (("state", "state"), ("next_step", "next"), ("severity", "sev"), ("fix", "fix")):
        if n.extra.get(key):
            d[out] = n.extra[key]
    if n.id in stale:
        d["stale"] = True
    if draft:
        d["draft"] = True
        d["decision"] = decision
    return d


def graph_payload(project) -> dict:
    """Summaries only (no bodies, no file references): the detail endpoint serves those."""
    stale = refresh._load_stale(project)
    nodes = project.list_nodes(include_history=True)
    ids = {n.id for n in nodes}
    out = [_summary_node(n, stale) for n in nodes]
    edges = [[e.src, e.dst, e.type] for e in project.graph.all_edges() if e.src in ids and e.dst in ids]
    if project.state == "onboarding":  # the draft is what the human is deciding on, so show it
        staged = staging.items(project)
        known = {i.node.id for i in staged}
        out += [_summary_node(i.node, stale, True, i.decision) for i in staged]
        edges += [[e.src, e.dst, e.type] for i in staged for e in i.edges if e.dst in known]
    try:
        cards = {c["id"]: c["title"] for c in json.loads((project.dir / "clusters.json").read_text(encoding="utf-8"))}
    except (OSError, ValueError, KeyError):
        cards = {}
    clusters = {n["cluster"]: cards.get(n["cluster"], n["cluster"]) for n in out if n.get("cluster")}
    return {"project": {"id": project.id, "name": project.name, "state": project.state}, "nodes": out, "edges": edges,
            "clusters": clusters, "stats": summary.project_stats(project)}


def _ref(r: dict) -> str:
    return r["path"] + (f"@{r['commit']}" if r.get("commit") else "") + (f":{r['lines']}" if r.get("lines") else "")


def node_payload(project, node_id: str) -> dict:
    node, draft_edges, draft = project.get_node(node_id), None, False
    if node is None and project.state == "onboarding":
        try:
            item = staging.get(project, node_id)
            node, draft_edges, draft = item.node, item.edges, True
        except UserError:
            node = None
    if node is None:
        raise _HttpError(404, f"no node {node_id}")

    def title_of(i: str) -> str:
        other = project.get_node(i)
        if other is None and draft:
            try:
                other = staging.get(project, i).node
            except UserError:
                pass
        return other.title if other else i

    if draft:
        outgoing = draft_edges
        incoming = [e for it in staging.items(project) for e in it.edges if e.dst == node_id]
    else:
        outgoing, incoming = project.graph.edges_from(node_id), project.graph.edges_to(node_id)
    links = [{"dir": "out", "type": e.type, "id": e.dst, "title": title_of(e.dst)} for e in outgoing]
    links += [{"dir": "in", "type": e.type, "id": e.src, "title": title_of(e.src)} for e in incoming]

    def brief_node(n) -> dict:
        return {"id": n.id, "title": n.title, "from": n.valid_from[:10], "until": (n.valid_until or "")[:10] or None}

    replaces, seen, frontier = [], {node_id}, [node_id]
    for _ in range(MAX_CHAIN):  # older notes this one replaced, oldest last
        nxt = []
        for nid in frontier:
            for e in project.graph.edges_from(nid):
                old = project.graph.get_node(e.dst) if e.type == "SUPERSEDES" and e.dst not in seen else None
                if old:
                    seen.add(old.id)
                    replaces.append(brief_node(old))
                    nxt.append(old.id)
        if not nxt:
            break
        frontier = nxt
    replaced_by, cur = [], node
    for _ in range(MAX_CHAIN):  # newer notes that replaced this one
        newer = project.get_node(cur.superseded_by) if cur.superseded_by else None
        if newer is None or newer.id in seen:
            break
        seen.add(newer.id)
        replaced_by.append(brief_node(newer))
        cur = newer

    stale = refresh._load_stale(project)
    return {"id": node.id, "type": node.type, "title": node.title, "summary": node.summary, "body": node.body,
            "status": node.status, "from": node.valid_from[:10], "until": (node.valid_until or "")[:10] or None,
            "superseded_by": node.superseded_by, "cluster": node.cluster_id, "source_tool": node.source_tool,
            "importance": node.importance, "access_count": node.access_count, "last_accessed": node.last_accessed,
            "refs": [_ref(r) for r in node.source_refs], "extra": node.extra,
            "stale": stale.get(node.id), "links": links, "chain": {"replaces": replaces, "replaced_by": replaced_by},
            "draft": draft}


def brief_payload(project) -> dict:
    cap = project.meta["caps"]["l0"]
    raw, kept, dropped = brief.build_l0(project, cap)
    inferred = sum(1 for n in project.list_nodes() if n.status == "inferred")
    return {"lines": kept, "text": "\n".join(kept), "raw": raw, "tokens": count_tokens(raw), "cap": cap,
            "dropped": dropped, "inferred_left_out": inferred}


def _status_for(e: BrainError) -> int:
    if isinstance(e, StateError):
        return 409
    if isinstance(e, UserError) and str(e).startswith("no "):
        return 404
    return 400


class Handler(BaseHTTPRequestHandler):
    server_version = "BrainViewer"
    sys_version = ""

    def log_message(self, *args):  # request lines can carry the token; log nothing
        pass

    # ---- plumbing ---------------------------------------------------------------------------------------------
    def _send(self, status: int, body: bytes, content_type: str) -> None:
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Connection", "close")
        for k, v in SECURITY_HEADERS.items():
            self.send_header(k, v)
        self.end_headers()
        self.wfile.write(body)
        self.close_connection = True

    def _json(self, status: int, obj) -> None:
        self._send(status, json.dumps(obj, separators=(",", ":")).encode("utf-8"), "application/json; charset=utf-8")

    def _host_ok(self) -> bool:
        port = self.server.server_address[1]
        return self.headers.get("Host", "") in {f"{HOST}:{port}", f"localhost:{port}", HOST, "localhost"}

    def _origin_ok(self) -> bool:
        port = self.server.server_address[1]
        origin = self.headers.get("Origin")
        if origin is not None and origin not in {f"http://{HOST}:{port}", f"http://localhost:{port}"}:
            return False
        return self.headers.get("Sec-Fetch-Site", "same-origin") in ("same-origin", "none")

    def _token_ok(self, supplied: str | None) -> bool:
        return bool(supplied) and hmac.compare_digest(supplied.encode(), self.server.token.encode())

    def _project(self, query: dict) -> Project:
        pid = (query.get("project") or [""])[0]
        if not PROJECT_ID_RE.match(pid):
            raise _HttpError(400, "project must be a registered project id")
        reg = Registry.open(brain_home())
        row = reg.get(pid) if reg else None
        if reg:
            reg.close()
        if row is None or row["id"] != pid:
            raise _HttpError(404, "unknown project")
        folder = next((Path(p) for p in row["paths"] if (Path(p) / MARKER_DIR / MARKER_FILE).is_file()), None)
        try:
            return Project(brain_home(), pid, folder)
        except UserError as e:
            raise _HttpError(404, str(e)) from e

    def _item_id(self, raw: str) -> str:
        item = unquote(raw)
        if not ITEM_ID_RE.match(item):
            raise _HttpError(400, "not a valid item id")
        return item

    # ---- request flow ---------------------------------------------------------------------------------------------
    def do_GET(self):
        self._handle("GET")

    def do_POST(self):
        self._handle("POST")

    def do_PUT(self):
        self._handle("PUT")

    def do_DELETE(self):
        self._handle("DELETE")

    def _handle(self, method: str) -> None:
        self._body = b""
        try:  # read the body first: replying and closing before the client finishes sending resets the connection
            length = int(self.headers.get("Content-Length") or 0)
        except ValueError:
            length = 0
        if 0 < length <= MAX_BODY:
            self._body = self.rfile.read(length)
        try:
            if not self._host_ok():
                raise _HttpError(403, "unexpected Host header")
            parts = urlsplit(self.path)
            query = parse_qs(parts.query)
            if not parts.path.startswith("/api/"):
                return self._static(method, parts.path)
            if method == "POST":
                if not self._token_ok(self.headers.get("X-Brain-Token")):
                    raise _HttpError(401, "missing or wrong token header")
                if not self._origin_ok():
                    raise _HttpError(403, "cross-origin request refused")
            elif not self._token_ok(self.headers.get("X-Brain-Token") or (query.get("token") or [None])[0]):
                raise _HttpError(401, "missing or wrong token")
            if method not in ("GET", "POST"):
                raise _HttpError(405, "method not allowed")
            segs = [s for s in parts.path[len("/api/"):].split("/") if s != ""]
            self._json(200, self._route(method, segs, query))
        except _HttpError as e:
            self._json(e.status, {"error": e.message})
        except BrainError as e:
            self._json(_status_for(e), {"error": str(e)})
        except Exception:  # a bug must not leak internals or hang the browser
            self._json(500, {"error": "internal error"})

    def _static(self, method: str, path: str) -> None:
        if method != "GET":
            raise _HttpError(405, "method not allowed")
        name = "index.html" if path in ("/", "/index.html") else path[len("/static/"):] if path.startswith("/static/") else None
        if name not in STATIC_FILES:  # an exact allow-list: no path is ever joined from the request
            raise _HttpError(404, "not found")
        self._send(200, (STATIC_DIR / name).read_bytes(), STATIC_FILES[name])

    def _route(self, method: str, segs: list[str], query: dict):
        if method == "GET":
            if segs == ["projects"]:
                return self._projects()
            if segs == ["version"]:
                return self._version(query)
            if len(segs) == 1 and segs[0] in ("graph", "brief", "review", "doctor"):
                return self._with_project(query, segs[0])
            if len(segs) == 2 and segs[0] == "node":
                node_id = self._item_id(segs[1])
                project = self._project(query)
                try:
                    return node_payload(project, node_id)
                finally:
                    project.close()
        elif len(segs) == 3 and segs[0] == "review" and segs[2] in ("approve", "reject", "edit"):
            return self._decide(query, self._item_id(segs[1]), segs[2])
        raise _HttpError(404, "not found")

    # ---- endpoints --------------------------------------------------------------------------------------------------
    def _projects(self) -> dict:
        reg = Registry.open(brain_home())
        rows = reg.list() if reg else []
        if reg:
            reg.close()
        return {"projects": [{"id": r["id"], "name": r["name"], "state": r["state"]} for r in rows],
                "current": self.server.current}

    def _version(self, query: dict) -> dict:
        """A cheap change signal for live refresh: file sizes and times only, no database is opened."""
        pid = (query.get("project") or [""])[0]
        if not PROJECT_ID_RE.match(pid):
            raise _HttpError(400, "project must be a registered project id")
        reg = Registry.open(brain_home())
        row = reg.get(pid) if reg else None
        if reg:
            reg.close()
        if row is None or row["id"] != pid:
            raise _HttpError(404, "unknown project")
        base = brain_home() / "projects" / pid
        parts = []
        for name in ("graph.sqlite", "graph.sqlite-wal", "meta.toml", "BRIEF.md", "pending", "staging"):
            try:
                st = (base / name).stat()
                parts.append(f"{name}:{st.st_mtime_ns}:{st.st_size}")
            except OSError:
                parts.append(f"{name}:-")
        return {"version": "|".join(parts)}

    def _with_project(self, query: dict, what: str):
        project = self._project(query)
        try:
            if what == "graph":
                return graph_payload(project)
            if what == "brief":
                return brief_payload(project)
            if what == "review":
                items = review.list_items(project)
                return {"state": project.state, "items": items,
                        "undecided": sum(1 for i in items if i["decision"] != "approved")}
            return checks.report(project)
        finally:
            project.close()

    def _read_json(self) -> dict:
        if (self.headers.get("Content-Type") or "").split(";")[0].strip().lower() != "application/json":
            raise _HttpError(415, "send application/json")
        try:
            length = int(self.headers.get("Content-Length") or 0)
        except ValueError:
            raise _HttpError(400, "bad Content-Length") from None
        if length > MAX_BODY:
            raise _HttpError(413, "body too large")
        try:
            data = json.loads(self._body or b"{}")
        except ValueError:
            raise _HttpError(400, "body is not valid JSON") from None
        if not isinstance(data, dict):
            raise _HttpError(400, "body must be a JSON object")
        return data

    def _decide(self, query: dict, item_id: str, action: str):
        body = self._read_json()
        project = self._project(query)
        try:
            if action == "approve":
                review.approve(project, item_id)
            elif action == "reject":
                review.reject(project, item_id)
            else:
                title, text = body.get("title"), body.get("summary")
                if not all(v is None or isinstance(v, str) for v in (title, text)):
                    raise _HttpError(400, "title and summary must be text")
                review.edit(project, item_id, title, text)
            return {"ok": True, "stats": summary.project_stats(project)}
        finally:
            project.close()


class ViewerServer(ThreadingHTTPServer):
    daemon_threads = True
    # No address reuse: on Windows SO_REUSEADDR lets a second program bind a port that is already serving, and
    # answer instead of us. Refusing to start is the safe outcome; the exclusive flag below enforces it.
    allow_reuse_address = False
    token: str
    current: str | None

    def server_bind(self) -> None:
        if hasattr(socket, "SO_EXCLUSIVEADDRUSE"):
            self.socket.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
        super().server_bind()


def make_server(port: int = 0, token: str | None = None, current: str | None = None) -> ViewerServer:
    server = ViewerServer((HOST, port), Handler)  # loopback only: never "" or 0.0.0.0
    server.token = token or secrets.token_urlsafe(24)
    server.current = current
    return server


def url_for(server: ViewerServer) -> str:
    """The token rides in the fragment, so it never reaches a server log or a Referer header."""
    return f"http://{HOST}:{server.server_address[1]}/#token={server.token}"
