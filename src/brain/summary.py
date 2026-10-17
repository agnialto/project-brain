"""The numbers shown in more than one place. `brain status` and the viewer's stats bar both read these functions,
so they cannot disagree (PRD section 10 acceptance)."""
import json

from brain import brief, checks, staging
from brain.tokens import count_tokens


def review_count(project) -> int:
    """Things waiting for a human: the undecided onboarding draft, or queued notes plus open merge proposals."""
    if project.state == "onboarding":
        return len(staging.undecided(project))
    open_merges = len(checks.merge_proposals(project))
    return project.pending_count() + open_merges


def cluster_count(project) -> int:
    path = project.dir / "clusters.json"
    try:
        return len(json.loads(path.read_text(encoding="utf-8"))) if path.is_file() else 0
    except json.JSONDecodeError:
        return 0


def l0_tokens(project) -> int:
    """Size of the get_briefing answer an agent would receive right now."""
    return count_tokens(brief.build_l0(project, project.meta["caps"]["l0"])[0])


def project_stats(project) -> dict:
    c = project.counts()
    return {"nodes": c["nodes"], "edges": c["edges"], "clusters": cluster_count(project), "superseded": c["superseded"],
            "pending": review_count(project), "l0_tokens": l0_tokens(project)}
