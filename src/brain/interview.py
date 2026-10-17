"""Onboarding interview (PRD section 5, step 6). Questions come from gaps in the scan; a human's answers
become `confirmed` staged nodes. Re-answering a question replaces what it created."""
import json
import re

from brain import staging
from brain.draft import clip, title_of
from brain.fsutil import atomic_write
from brain.models import Edge, Node, new_id
from brain.scan import LANGS

LANG_NAMES = set(LANGS.values())
MAX_WHY = 4


def _answers_path(project):
    return project.dir / "staging" / "answers.json"


def _answered(project) -> dict:
    p = _answers_path(project)
    return json.loads(p.read_text(encoding="utf-8")) if p.is_file() else {}


def _project_node(project):
    return next((i for i in staging.items(project) if i.node.type == "Project"), None)


def questions(project) -> list[dict]:
    """5 to 10 targeted questions, each marked answered or not."""
    done = _answered(project)
    item = _project_node(project)
    stack = [s for s in (item.node.extra.get("stack", []) if item else []) if s not in LANG_NAMES]
    qs = [{"id": "goal", "text": "What is this project's goal, in one line?"}]
    if not stack:
        qs.append({"id": "stack", "text": "What stack does it use or will it use? (comma separated)"})
    qs += [{"id": f"why:{t}", "text": f"Why was {t} chosen? (one line)"} for t in stack[:MAX_WHY]]
    qs += [
        {"id": "offlimits", "text": "What is off-limits: files, approaches, dependencies? (one per line)"},
        {"id": "failures", "text": "What has failed before that we must not repeat? (what was tried, what went wrong)"},
        {"id": "next", "text": "What is the next step?"},
        {"id": "notes", "text": "Anything the next session must know before starting? (one per line)"},
    ]
    for q in qs:
        q["answered"] = q["id"] in done
    return qs[:10]


def _lines(value) -> list[str]:
    if isinstance(value, list):
        return [str(v).strip() for v in value if str(v).strip()]
    return [l.strip(" -*\t") for l in re.split(r"[\n;]+", str(value)) if l.strip(" -*\t")]


def _confirmed(type_: str, title: str, summary: str, extra: dict, body: str = "") -> Node:
    return Node(id=new_id(type_), type=type_, title=title_of(title) or type_, summary=clip(summary), status="confirmed",
                body=body, extra={k: v for k, v in extra.items() if v not in (None, "", [])})


def _ensure_project(project) -> "staging.Item":
    item = _project_node(project)
    if item:
        return item
    name = project.name
    node = Node(id=new_id("Project"), type="Project", title=title_of(name), summary=f"Project {name}", status="scanned")
    staging.stage_many(project, [(node, [])])
    return staging.get(project, node.id)


def apply(project, answers: dict) -> list[str]:
    """Stage confirmed nodes for the given answers. Returns the ids created."""
    done = _answered(project)
    created: dict[str, list[str]] = {}
    for qid, value in answers.items():
        for old in done.get(qid, []):
            staging.delete(project, old)  # re-answering replaces
        made: list[Node] = []
        if qid in ("goal", "stack"):
            item = _ensure_project(project)
            node = item.node
            if qid == "goal":
                node.extra["goal"] = clip(str(value), 280)
                node.summary = clip(f"{node.title}: {node.extra['goal']}")
            else:
                node.extra["stack"] = [s.strip() for s in str(value).split(",") if s.strip()][:10]
            node.status = "confirmed"
            staging.replace(project, node, item.edges)
            done.setdefault(qid, [])
            created[qid] = []
            continue
        if qid.startswith("why:"):
            tech = qid[4:]
            made.append(_confirmed("Decision", f"Why {tech}", f"{tech} - {value}", {"choice": tech, "reason": str(value)}))
        elif qid == "offlimits":
            made += [_confirmed("Constraint", l, l, {"rule": l, "scope": "project"}) for l in _lines(value)]
        elif qid == "failures":
            for f in value if isinstance(value, list) else []:
                made.append(_confirmed("Failure", f["tried"], f"{f['symptom']} (tried: {f['tried']})",
                                       {"tried": f["tried"], "symptom": f["symptom"], "root_cause": f.get("root_cause"),
                                        "fix": f.get("fix"), "severity": f.get("severity", "medium")}))
        elif qid == "next":
            text = str(value).strip()
            made.append(_confirmed("Task", text, f"{text} [todo]", {"state": "todo", "next_step": clip(text, 300)}))
        elif qid == "notes":
            gotchas = _lines(value)
            nxt = str(answers.get("next") or "see open tasks")
            made.append(_confirmed("Session", "First handoff", f"Onboarding notes: {'; '.join(gotchas)}",
                                   {"done": [], "in_progress": [], "next_step": clip(nxt, 300), "gotchas": gotchas}))
        else:
            continue
        # staged as confirmed (the human's own words) but still listed in `brain review` for approval
        staging.stage_many(project, [(n, []) for n in made], allow_confirmed=True)
        created[qid] = [n.id for n in made]
    done.update(created)
    atomic_write(_answers_path(project), json.dumps(done, indent=2))
    return [i for ids in created.values() for i in ids]
