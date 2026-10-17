"""Free scan (PRD section 5, step 2). No AI calls, no network. Reads structure and a few facts, never secrets.

Respects .gitignore and .brainignore, never opens .env or key files, and keeps only summaries and pointers.
"""
import fnmatch
import json
import os
import re
import subprocess
import time
import tomllib
from collections import Counter
from dataclasses import dataclass, field
from pathlib import Path, PurePosixPath

from brain.ignore import IgnoreRules
from brain.paths import find_executable
from brain.redact import redact

SECRET_FILES = (".env", ".env.*", "*.pem", "*.key", "*.pfx", "*.p12", "id_rsa*", "id_ed25519*", "id_dsa*",
                "*.keystore", "*.jks", ".netrc", ".pgpass", "*.kdbx", "credentials", "credentials.*",
                "secrets.*", "*.secret", "*.secrets", "service-account*.json", ".npmrc", ".pypirc")
SKIP_DIRS = {".git", ".hg", ".svn", "node_modules", ".venv", "venv", "env", "__pycache__", ".mypy_cache",
             ".pytest_cache", ".ruff_cache", "dist", "build", "target", ".next", ".nuxt", ".gradle", ".idea",
             ".vscode", "vendor", "site-packages", ".brain", ".dart_tool", ".tox", "coverage"}
LANGS = {".py": "python", ".js": "javascript", ".jsx": "javascript", ".ts": "typescript", ".tsx": "typescript",
         ".go": "go", ".rs": "rust", ".java": "java", ".kt": "kotlin", ".rb": "ruby", ".php": "php", ".c": "c",
         ".h": "c", ".cpp": "c++", ".cs": "c#", ".swift": "swift", ".dart": "dart", ".vue": "vue",
         ".svelte": "svelte", ".sql": "sql", ".sh": "shell"}
DOC_EXT = {".md", ".rst", ".txt"}
READ_EXT = set(LANGS) | DOC_EXT | {".toml", ".yaml", ".yml"}
IMPORT_EXT = {".py", ".js", ".jsx", ".ts", ".tsx"}
CONTAINERS = ("src", "packages", "apps", "services", "lib", "app", "cmd", "internal", "modules", "plugins")
NON_COMPONENT = {"tests", "test", "docs", "doc", "scripts", "examples", "tools", "migrations", "fixtures",
                 "assets", "static", "public", "config", "__tests__", "spec", "benchmarks", "data"}
ENTRY_NAMES = ("main.py", "__main__.py", "app.py", "manage.py", "wsgi.py", "asgi.py", "index.js", "index.ts",
               "main.js", "main.ts", "server.js", "server.ts", "main.go", "main.rs", "lib.rs", "Program.cs", "main.dart")
CI_FILES = (".github/workflows/*.yml", ".github/workflows/*.yaml", ".gitlab-ci.yml", "Jenkinsfile",
            "azure-pipelines.yml", ".circleci/config.yml")
ADR_RE = re.compile(r"(^|/)(adrs?|decisions?|architecture-decisions)/[^/]+\.md$|(^|/)adr[-_ ]?\d+[^/]*\.md$", re.I)
TODO_RE = re.compile(r"(?:^|\s)(?:#|//|/\*|\*|--|<!--)\s*(TODO|FIXME|HACK|XXX)\b[:\s(]*(.*)")  # not inside a string
PY_IMPORT = re.compile(r"^\s*(?:from\s+([.\w]+)\s+import|import\s+([\w.]+))", re.M)
JS_IMPORT = re.compile(r"""(?:from\s+|import\s+|require\(\s*)['"]([^'"]+)['"]""")
DECISION_RE = re.compile(r"^(switch|migrat|move|replace|adopt|drop|remove|upgrade|introduce)\w*\b|"
                         r"\b(instead of|in favou?r of|switch(?:ed)? to|migrat\w+ to)\b", re.I)
FAILURE_RE = re.compile(r"^revert\b|\brevert(?:s|ed)?\b|\bregress|\bworkaround\b", re.I)  # not "hotfix": release chores use it
MAX_READ_BYTES = 200_000
MAX_TEXT_FILES = 8000
TIME_BUDGET_S = 30
PER_FILE_PLAN_TOKENS = 4000
MAX_PLAN_CONNECTED = 30


@dataclass
class FileInfo:
    path: str
    size: int
    mtime_ns: int


@dataclass
class Scan:
    folder: Path
    files: list = field(default_factory=list)
    name: str = ""
    goal: str = ""
    stack: list = field(default_factory=list)
    languages: dict = field(default_factory=dict)
    components: list = field(default_factory=list)
    todos: list = field(default_factory=list)
    adrs: list = field(default_factory=list)
    history_decisions: list = field(default_factory=list)
    history_failures: list = field(default_factory=list)
    manifests: list = field(default_factory=list)
    entry_points: list = field(default_factory=list)
    readmes: list = field(default_factory=list)
    docs: list = field(default_factory=list)
    tests: dict = field(default_factory=dict)
    ci: list = field(default_factory=list)
    in_degree: dict = field(default_factory=dict)
    truncated: bool = False
    is_git: bool = False

    @property
    def empty(self) -> bool:
        return not self.files

    def to_dict(self) -> dict:
        d = {k: v for k, v in self.__dict__.items() if k not in ("folder", "files")}
        d["folder"] = str(self.folder)
        d["files"] = [f.path for f in self.files]
        return d

    def full_plan(self) -> list[dict]:
        """Every file worth reading, in priority order, each with an estimated token cost."""
        sizes = {f.path: f.size for f in self.files}
        order: list[tuple[str, str]] = [(p, "readme") for p in self.readmes] + [(p, "manifest") for p in self.manifests]
        order += [(p, "entry point") for p in self.entry_points]
        connected = sorted((p for p in sizes if os.path.splitext(p)[1] in IMPORT_EXT),
                           key=lambda p: (-self.in_degree.get(p, 0), p))[:MAX_PLAN_CONNECTED]
        order += [(p, f"imported by {self.in_degree.get(p, 0)} files") for p in connected]
        adr_paths = [a["path"] for a in self.adrs]
        order += [(p, "decision record") for p in adr_paths]
        order += [(p, "documentation") for p in self.docs if p not in adr_paths]
        seen, plan = set(), []
        for path, reason in order:
            if path in seen or path not in sizes:
                continue
            seen.add(path)
            plan.append({"path": path, "reason": reason, "tokens": min(-(-sizes[path] // 4), PER_FILE_PLAN_TOKENS)})
        return plan

    def reading_plan(self, cap: int) -> tuple[list[dict], int]:
        """The plan cut at the cap (a hard stop at the first file that does not fit) and its token total."""
        plan, total = [], 0
        for item in self.full_plan():
            if total + item["tokens"] > cap:
                break
            plan.append(item)
            total += item["tokens"]
        return plan, total


# ---- file listing ---------------------------------------------------------------------------------
def _is_secret(name: str) -> bool:
    return any(fnmatch.fnmatch(name.lower(), pat.lower()) for pat in SECRET_FILES)


def _git(folder: Path, *args: str, timeout: int = 60) -> str | None:
    git = find_executable("git", avoid=[folder])  # never a git.exe planted in the folder being scanned
    if git is None:
        return None
    try:
        r = subprocess.run([git, "-C", str(folder), *args], capture_output=True, timeout=timeout)
    except (OSError, subprocess.SubprocessError):
        return None
    return r.stdout.decode("utf-8", errors="replace") if r.returncode == 0 else None


def list_files(folder: Path) -> tuple[list[FileInfo], bool]:
    """Files that may be scanned: git-aware ignores, .brainignore, no secret files, no vendored folders."""
    folder = Path(folder)
    brain_rules = IgnoreRules.from_file(folder / ".brainignore")
    rels: list[str] = []
    is_git = False
    listing = _git(folder, "ls-files", "-z", "-c", "-o", "--exclude-standard") if (folder / ".git").exists() else None
    if listing is not None:
        is_git = True
        rels = [p for p in listing.split("\0") if p]
    else:
        rules = IgnoreRules.from_file(folder / ".gitignore")
        for root, dirs, names in os.walk(folder):
            rel_root = Path(root).relative_to(folder).as_posix()
            rel_root = "" if rel_root == "." else rel_root
            dirs[:] = [d for d in dirs if d not in SKIP_DIRS
                       and not rules.ignored(f"{rel_root}/{d}".lstrip("/"), True)]
            rels += [f"{rel_root}/{n}".lstrip("/") for n in names]
        rels = [r for r in rels if not rules.ignored(r)]
    out = []
    for rel in rels:
        parts = rel.split("/")
        if any(p in SKIP_DIRS for p in parts[:-1]) or _is_secret(parts[-1]) or brain_rules.ignored(rel):
            continue
        try:
            st = os.stat(folder / rel)
        except OSError:
            continue  # listed by git but gone from disk
        if os.path.isfile(folder / rel):
            out.append(FileInfo(rel, st.st_size, st.st_mtime_ns))
    out.sort(key=lambda f: f.path)
    return out, is_git


# ---- manifests --------------------------------------------------------------------------------------
def _dep_name(spec: str) -> str:
    return re.split(r"[<>=!~\[;\s(]", spec.strip(), maxsplit=1)[0].lower()


def _read_text(folder: Path, rel: str, limit: int = MAX_READ_BYTES) -> str:
    try:
        with open(folder / rel, "rb") as f:
            return f.read(limit).decode("utf-8", errors="ignore")
    except OSError:
        return ""


def _manifest_facts(folder: Path, rel: str) -> dict:
    text, base = _read_text(folder, rel), os.path.basename(rel)
    facts = {"name": "", "description": "", "deps": [], "entry": []}
    try:
        if base == "package.json":
            d = json.loads(text)
            facts.update(name=d.get("name", ""), description=d.get("description", ""),
                         deps=list(d.get("dependencies", {}))[:8])
            for key in ("main", "module"):
                if isinstance(d.get(key), str):
                    facts["entry"].append(d[key])
            if isinstance(d.get("bin"), str):
                facts["entry"].append(d["bin"])
        elif base == "pyproject.toml":
            d = tomllib.loads(text)
            proj = d.get("project") or d.get("tool", {}).get("poetry", {})
            deps = proj.get("dependencies", [])
            deps = list(deps) if isinstance(deps, dict) else [_dep_name(x) for x in deps]
            facts.update(name=proj.get("name", ""), description=proj.get("description", ""),
                         deps=[x for x in deps if x and x != "python"][:8])
        elif base.startswith("requirements") and base.endswith(".txt"):
            facts["deps"] = [_dep_name(l) for l in text.splitlines() if l.strip() and not l.startswith(("#", "-"))][:8]
        elif base == "go.mod":
            m = re.search(r"^module\s+(\S+)", text, re.M)
            facts["name"] = m.group(1).split("/")[-1] if m else ""
            facts["deps"] = [r.split("/")[-1] for r in re.findall(r"^\s+(\S+)\s+v", text, re.M)][:8]
        elif base == "Cargo.toml":
            d = tomllib.loads(text)
            facts.update(name=d.get("package", {}).get("name", ""),
                         description=d.get("package", {}).get("description", ""),
                         deps=list(d.get("dependencies", {}))[:8])
    except (ValueError, tomllib.TOMLDecodeError):
        pass
    return facts


MANIFEST_NAMES = ("package.json", "pyproject.toml", "go.mod", "Cargo.toml")


def _readme_goal(text: str) -> str:
    for para in re.split(r"\n\s*\n", text):
        lines = [l.strip() for l in para.splitlines() if l.strip()]
        if lines and not lines[0].startswith(("#", "![", "[![", "<", "```", "---", "===")):
            return " ".join(lines)[:280]
    return ""


# ---- structure --------------------------------------------------------------------------------------
def _components(files: list[FileInfo]) -> list[dict]:
    code = [f for f in files if os.path.splitext(f.path)[1] in LANGS]
    by_dir: dict[str, list[FileInfo]] = {}
    for f in code:
        parts = f.path.split("/")
        for i in range(1, len(parts)):
            by_dir.setdefault("/".join(parts[:i]), []).append(f)

    def subdirs(d: str) -> list[str]:
        depth = d.count("/") + 1 if d else 0
        return sorted(k for k in by_dir if k.count("/") == depth and (not d or k.startswith(d + "/"))
                      and PurePosixPath(k).name not in NON_COMPONENT)

    found: list[str] = []
    for c in CONTAINERS:
        if c in by_dir:
            subs = subdirs(c)
            if len(subs) == 1 and subdirs(subs[0]):  # python-style src/<package>/<components>
                subs = subdirs(subs[0])
            found += subs
    if not found:
        found = subdirs("")
    out = []
    for d in sorted(set(found), key=lambda k: (-len(by_dir[k]), k))[:20]:
        langs = Counter(LANGS[os.path.splitext(f.path)[1]] for f in by_dir[d])
        out.append({"name": PurePosixPath(d).name, "path": d, "files": len(by_dir[d]), "language": langs.most_common(1)[0][0]})
    return out


def _resolve_imports(files: list[FileInfo], raw: dict[str, list[tuple[str, str]]]) -> dict[str, int]:
    """Count how many files import each file. Regex-based: it ranks files, it does not prove anything."""
    paths = {f.path for f in files}
    suffix: dict[str, set[str]] = {}
    for p in paths:
        if p.endswith(".py"):
            parts = p[:-3].split("/")
            if parts[-1] == "__init__":
                parts = parts[:-1]
            for i in range(len(parts)):
                suffix.setdefault(".".join(parts[i:]), set()).add(p)
    degree: Counter = Counter()
    for importer, refs in raw.items():
        base = importer.rsplit("/", 1)[0] if "/" in importer else ""
        hit: set[str] = set()
        for kind, ref in refs:
            if kind == "py":
                dots = len(ref) - len(ref.lstrip("."))
                if dots:
                    up = base.split("/") if base else []
                    up = up[: max(0, len(up) - (dots - 1))]
                    rel = ".".join(x for x in ref.lstrip(".").split(".") if x)
                    cand = "/".join(up + rel.split(".")) if rel else "/".join(up)
                    for c in (cand + ".py", cand + "/__init__.py"):
                        if c in paths:
                            hit.add(c)
                else:
                    targets = suffix.get(ref, set())
                    if len(targets) == 1:
                        hit |= targets
            elif ref.startswith(("./", "../", "@/", "~/")):
                root = "src" if ref[:2] in ("@/", "~/") else base
                joined = os.path.normpath(f"{root}/{ref[2:]}" if ref[:2] in ("@/", "~/") else f"{base}/{ref}").replace("\\", "/")
                for ext in ("", ".js", ".jsx", ".ts", ".tsx", "/index.js", "/index.ts", "/index.tsx"):
                    if joined + ext in paths:
                        hit.add(joined + ext)
                        break
        hit.discard(importer)
        degree.update(hit)
    return dict(degree)


def _history(folder: Path, scan: Scan) -> None:
    out = _git(folder, "log", "--no-merges", "-n", "300", "--name-only", "--format=%x1e%H%x1f%s%x1f%cI")
    if not out:
        return
    seen: set[str] = set()
    known = {f.path for f in scan.files}
    for rec in out.split("\x1e"):
        head, _, names = rec.partition("\n")
        parts = head.split("\x1f")
        if len(parts) != 3:
            continue
        sha, subject, date = parts
        subject = redact(subject.strip())[0]
        if subject.lower() in seen or subject.lower().startswith("initial commit"):
            continue
        files = [n for n in names.split("\n") if n.strip()]
        path = next((n for n in files if n in known), files[0] if files else ".")
        entry = {"subject": subject, "commit": sha[:12], "date": date[:10], "path": path}
        if FAILURE_RE.search(subject) and len(scan.history_failures) < 6:
            scan.history_failures.append(entry)
            seen.add(subject.lower())
        elif DECISION_RE.search(subject) and len(scan.history_decisions) < 8:
            scan.history_decisions.append(entry)
            seen.add(subject.lower())


def _adr(folder: Path, rel: str) -> dict | None:
    text = _read_text(folder, rel)
    h1 = re.search(r"^#\s+(.+)$", text, re.M)
    title = re.sub(r"^(adr[-_ ]?)?\d+[.:)\s-]*", "", (h1.group(1) if h1 else PurePosixPath(rel).stem), flags=re.I).strip()
    section = re.search(r"^##\s+Decision\s*\n+(.+?)(?:\n\s*\n|\n##|\Z)", text, re.M | re.S)
    summary = section.group(1) if section else _readme_goal(re.sub(r"^#.*$", "", text, flags=re.M))
    summary = " ".join(redact(summary)[0].split())[:280]
    return {"title": redact(title or PurePosixPath(rel).stem)[0], "summary": summary, "path": rel} if summary or title else None


def scan_folder(folder: Path, only: set[str] | None = None) -> Scan:
    """Scan a folder. With `only`, the content pass (TODOs, imports, decision records) covers just those paths."""
    folder = Path(folder).resolve()
    scan = Scan(folder=folder)
    scan.files, scan.is_git = list_files(folder)
    paths = [f.path for f in scan.files]
    scan.languages = dict(Counter(LANGS[os.path.splitext(p)[1]] for p in paths if os.path.splitext(p)[1] in LANGS).most_common())

    top = [p for p in paths if "/" not in p]
    scan.readmes = [p for p in top if re.match(r"readme(\.(md|rst|txt))?$", p, re.I)]
    scan.manifests = [p for p in paths if os.path.basename(p) in MANIFEST_NAMES and p.count("/") <= 1]
    scan.manifests += [p for p in top if re.match(r"requirements.*\.txt$", p)]
    facts = [_manifest_facts(folder, m) for m in scan.manifests]
    scan.name = next((f["name"] for f in facts if f["name"]), "") or folder.name
    description = next((f["description"] for f in facts if f["description"]), "")
    goal = _readme_goal(_read_text(folder, scan.readmes[0])) if scan.readmes else ""
    scan.goal = redact(goal or description)[0]
    deps = []
    for f in facts:
        deps += [d for d in f["deps"] if d and d not in deps]
    scan.stack = list(scan.languages)[:2] + deps[:8]

    scan.components = _components(scan.files)
    scan.tests = next(({"path": d, "files": sum(1 for p in paths if p.startswith(d + "/"))}
                       for d in ("tests", "test", "__tests__", "spec") if any(p.startswith(d + "/") for p in paths)), {})
    scan.ci = [p for p in paths if any(fnmatch.fnmatch(p, pat) for pat in CI_FILES)]
    scan.docs = [p for p in paths if p.lower().endswith(".md") and p.lower().startswith(("docs/", "doc/"))][:20]
    entry = [e for f in facts for e in f["entry"]]
    named = sorted((p for p in paths if os.path.basename(p) in ENTRY_NAMES and p.count("/") <= 3),
                   key=lambda p: (p.count("/"), p))
    scan.entry_points = [p for p in dict.fromkeys(entry + named) if p in set(paths)][:6]

    # one pass over readable files: TODO comments, imports, decision records
    deadline = time.time() + TIME_BUDGET_S
    readable = [f for f in scan.files if os.path.splitext(f.path)[1] in READ_EXT and f.size <= MAX_READ_BYTES
                and (only is None or f.path in only)]
    readable.sort(key=lambda f: (f.path.count("/"), f.path))
    if len(readable) > MAX_TEXT_FILES:
        scan.truncated, readable = True, readable[:MAX_TEXT_FILES]
    raw_imports: dict[str, list] = {}
    todos = []
    for i, f in enumerate(readable):
        if i % 200 == 0 and time.time() > deadline:
            scan.truncated = True
            break
        ext = os.path.splitext(f.path)[1]
        text = _read_text(folder, f.path)
        if ADR_RE.search(f.path) and len(scan.adrs) < 15:
            adr = _adr(folder, f.path)
            if adr:
                scan.adrs.append(adr)
        if ext in LANGS and any(k in text for k in ("TODO", "FIXME", "HACK", "XXX")):
            for n, line in enumerate(text.splitlines(), 1):
                m = TODO_RE.search(line)
                if m and m.group(2).strip().rstrip("*/-> ").strip():
                    todos.append({"kind": m.group(1), "text": redact(m.group(2).strip().rstrip("*/-> ").strip()[:120])[0],
                                  "path": f.path, "line": n})
        if ext in IMPORT_EXT and only is None:
            refs = [("py", a or b) for a, b in PY_IMPORT.findall(text)] if ext == ".py" else [("js", r) for r in JS_IMPORT.findall(text)]
            if refs:
                raw_imports[f.path] = refs
    rank = {"FIXME": 0, "HACK": 1, "XXX": 2, "TODO": 3}
    todos.sort(key=lambda t: (rank[t["kind"]], t["path"].count("/"), t["path"], t["line"]))
    seen_text: set[str] = set()
    for t in todos:
        if t["text"].lower() not in seen_text and len(scan.todos) < 15:
            seen_text.add(t["text"].lower())
            scan.todos.append(t)
    scan.in_degree = _resolve_imports(scan.files, raw_imports)
    if only is None and scan.is_git:
        _history(folder, scan)
    return scan
