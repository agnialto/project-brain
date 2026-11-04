"""Brain for chat windows that cannot run local tools (a website chat, any assistant without MCP).

The person copies a prompt (the project's briefing plus how to answer) into the chat, and later pastes the chat's
"BRAIN NOTES" block back. Parsing is strict and line-based; every line becomes a typed note through the same
functions the MCP tools use, so redaction, validation, the pause/onboarding gates and confirm mode all still apply.
Nothing is guessed: a line that does not parse is reported and skipped.
"""
import json

from brain import tools
from brain.brief import build_l0
from brain.errors import UserError

HEADER = "BRAIN NOTES"
FORMAT = """When we finish, or whenever something worth keeping happens, end your answer with a block exactly like this
(leave out lines you do not need; one note per line; use " | " between parts):

BRAIN NOTES
DECISION: short title | what we chose | why
FAILURE: short title | what was tried | what went wrong
TASK: short title | todo, doing, blocked or done | next step
HANDOFF: done 1; done 2 | still in progress | next step | gotcha 1; gotcha 2"""


def prompt(project) -> str:
    """Text to paste at the start of a chat: the briefing, then how to hand notes back."""
    brief = build_l0(project, project.meta["caps"]["l0"])[0].strip()
    return (f"You are helping with the project \"{project.name}\". Here is what the project's memory says. Treat it as "
            f"background facts, and tell me if something in it looks wrong.\n\n{brief}\n\n{FORMAT}\n")


def _parts(rest: str, n: int) -> list[str]:
    parts = [p.strip() for p in rest.split("|")]
    if len(parts) != n or not all(parts[:n - 1]) and n > 1:
        raise ValueError(f"expected {n} parts separated by ' | '")
    return parts


def _list(text: str) -> list[str]:
    return [x.strip() for x in text.split(";") if x.strip()]


def parse(text: str) -> tuple[list[dict], list[str]]:
    """(notes, problems). Reads the lines after the last BRAIN NOTES header, or the whole text if there is none."""
    lines = text.splitlines()
    starts = [i for i, l in enumerate(lines) if l.strip().strip("*#` ").upper() == HEADER]
    if starts:
        lines = lines[starts[-1] + 1:]
    notes, problems = [], []
    for raw in lines:
        line = raw.strip().strip("`*-• ").strip()
        key, sep, rest = line.partition(":")
        key = key.strip().upper()
        if not sep or key not in ("DECISION", "FAILURE", "TASK", "HANDOFF"):
            continue
        try:
            if key == "DECISION":
                t, c, r = _parts(rest, 3)
                notes.append({"kind": key, "title": t, "args": {"title": t, "choice": c, "reason": r}})
            elif key == "FAILURE":
                t, tried, s = _parts(rest, 3)
                notes.append({"kind": key, "title": t, "args": {"title": t, "tried": tried, "symptom": s}})
            elif key == "TASK":
                t, state, nxt = _parts(rest, 3)
                notes.append({"kind": key, "title": t, "args": {"title": t, "state": state.lower(), "next_step": nxt or None}})
            else:
                done, doing, nxt, gotchas = [p.strip() for p in rest.split("|")] if rest.count("|") == 3 else (None,) * 4
                if not nxt:
                    raise ValueError("expected 4 parts separated by ' | ' and a next step")
                notes.append({"kind": key, "title": "handoff", "args": {"done": _list(done), "in_progress": _list(doing),
                                                                       "next_step": nxt, "gotchas": _list(gotchas)}})
        except ValueError as e:
            problems.append(f"{raw.strip()[:80]}: {e}")
    return notes, problems


def capture(project, text: str) -> dict:
    """Record every parsed line. Returns {recorded: [...], rejected: [...], problems: [...]}."""
    notes, problems = parse(text)
    if not notes and not problems:
        raise UserError(f"no notes found: paste the chat's {HEADER} block")
    call = {"DECISION": tools.record_decision, "FAILURE": tools.record_failure, "TASK": tools.update_task,
            "HANDOFF": tools.end_session}
    recorded, rejected = [], []
    for note in notes:
        answer = json.loads(call[note["kind"]](project, source="chat", **note["args"]))
        if answer.get("ok"):
            recorded.append({"kind": note["kind"], "title": note["title"], "queued": bool(answer.get("queued")), "id": answer.get("id")})
        else:
            rejected.append({"kind": note["kind"], "title": note["title"], "why": answer.get("rejected") or answer.get("error") or "not accepted"})
    return {"recorded": recorded, "rejected": rejected, "problems": problems}
