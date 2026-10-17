"""`brain init` after the project exists: free scan, draft, estimate, reading plan (PRD section 5, steps 2-5).

Brain makes no model calls. The editor's agent does the reading, within the plan's token cap, and proposes extra
notes with `brain stage`; the human answers the interview and approves everything in `brain review`.
"""
import json
from pathlib import Path

from brain import adopt as adoptmod
from brain import staging
from brain.draft import build_draft
from brain.fsutil import atomic_write
from brain.scan import Scan, scan_folder

DEFAULT_CAP = 60_000


def _guide(project, plan: list[dict], total: int, cap: int, empty: bool) -> str:
    files = "\n".join(f"- {p['path']} ({p['reason']}, ~{p['tokens']} tokens)" for p in plan) or "- (none: scan the folder yourself)"
    reading = ("This folder is empty: skip reading and go to the interview." if empty else
               f"Read only these files, at most {cap:,} tokens in total (plan: {total:,}). Stop at the cap.\n{files}")
    return f"""# Onboarding: {project.name}
State: onboarding. The memory tools reject writes until the human approves the draft (R9).

## 1. Read
{reading}

## 2. Propose notes (optional)
Run `brain stage --file notes.json`, a JSON list of
`{{"type": "Decision|Failure|Constraint|Task|Component", "title": "<=12 words", "summary": "<=300 chars",
"status": "scanned|inferred", "extra": {{}}, "files": ["path"], "touches": ["component title"]}}`.
Use `scanned` only for facts you read in code; guesses are `inferred`. Never `confirmed`. No code, secrets or chat text.

## 3. Interview the human
`brain interview --json` lists the questions. Ask them, then `brain interview --answers answers.json`
with {{"goal": "...", "next": "...", ...}}.

## 4. Review
Tell the human to run `brain review` (or open `brain view`). Nothing is live until they approve and commit.
"""


def write_plan(project, scan: Scan, cap: int, ask, assume_yes: bool, out=print) -> bool:
    """Estimate, stop and ask when over the cap, then write the plan. False means the user declined."""
    full = scan.full_plan()
    estimate = sum(p["tokens"] for p in full)
    plan, total = scan.reading_plan(cap)
    if estimate > cap:
        out(f"Reading estimate of {estimate:,} tokens exceeds the cap of {cap:,}.")
        if assume_yes:
            out(f"Trimmed to {len(plan)} of {len(full)} files ({total:,} tokens) because of --yes.")
        elif ask(f"Trim the reading plan to fit ({len(plan)} of {len(full)} files, {total:,} tokens)? [y/N] ").lower() not in ("y", "yes"):
            out("Stopped before writing a plan. Raise the cap with 'brain plan --cap N', or accept the trim.")
            return False
    sdir = project.dir / "staging"
    atomic_write(sdir / "reading_plan.json", json.dumps(
        {"cap": cap, "estimate_tokens": estimate, "total_tokens": total, "skipped": len(full) - len(plan), "files": plan}, indent=2))
    atomic_write(sdir / "ONBOARDING.md", _guide(project, plan, total, cap, scan.empty))
    out(f"Reading plan: {len(plan)} files, {total:,} tokens (cap {cap:,}).")
    return True


def start(project, folder: Path, cap: int, ask, assume_yes: bool, adopt_paths: list[str] | None = None, out=print) -> int:
    scan = scan_folder(folder)
    items = [] if scan.empty else build_draft(scan)
    if adopt_paths:
        items += adoptmod.extract(adopt_paths)
    if scan.empty:
        out("Empty project: nothing to scan. The interview will seed the first brief.")
    else:
        out(f"Scanned {len(scan.files):,} files" + (" (partial: time or file budget reached)" if scan.truncated else "") + ".")
    if items:
        staging.stage_many(project, items)
        by_status = {s: sum(1 for n, _ in items if n.status == s) for s in ("scanned", "inferred")}
        out(f"Draft staged: {len(items)} items ({by_status['scanned']} scanned, {by_status['inferred']} inferred). Nothing is live yet.")
    if not write_plan(project, scan, cap, ask, assume_yes, out):
        return 1
    out("Next: have the agent read the plan, then 'brain interview', then 'brain review'. See staging/ONBOARDING.md.")
    return 0


def replan(project, folder: Path, cap: int, ask, assume_yes: bool, out=print) -> int:
    return 0 if write_plan(project, scan_folder(folder), cap, ask, assume_yes, out) else 1
