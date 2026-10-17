"""The one place human decisions are applied. `brain review` and the viewer both call these functions,
so approving in either has the same effect on the store (PRD section 10)."""
from brain import activity, checks, pending, staging, worker
from brain.errors import UserError


def list_items(project) -> list[dict]:
    """Onboarding: the staged draft. Otherwise: notes waiting in the pending queue."""
    out = []
    if project.state == "onboarding":
        for i in staging.items(project):
            n = i.node
            out.append({"id": n.id, "type": n.type, "status": n.status, "title": n.title, "summary": n.summary,
                        "decision": i.decision, "source": "staging"})
    else:
        for item_id in pending.ids(project):
            n = pending.load(project, item_id)[0]
            out.append({"id": n.id, "type": n.type, "status": n.status, "title": n.title, "summary": n.summary,
                        "decision": None, "source": "pending"})
        proposals = checks.merge_proposals(project)  # the worker never merges a confirmed note on its own
        titles = {n.id: n for n in project.list_nodes(types=None)} if proposals else {}
        for prop in proposals:
            keep, drop = titles[prop["keep"]], titles[prop["drop"]]
            out.append({"id": prop["id"], "type": "Merge", "status": "proposal", "decision": None,
                        "title": f"Merge {drop.title!r} into {keep.title!r}",
                        "summary": f"{drop.type} notes, similarity {prop['similarity']}", "source": "proposal"})
    return out


def approve(project, item_id: str):
    activity.log(project, "review", action="approve", id=item_id)
    if item_id.startswith("mrg_"):
        return worker.apply_proposal(project, item_id, accept=True)
    return staging.approve(project, item_id) if project.state == "onboarding" else project.approve_pending(item_id)


def reject(project, item_id: str) -> None:
    activity.log(project, "review", action="reject", id=item_id)
    if item_id.startswith("mrg_"):
        worker.apply_proposal(project, item_id, accept=False)
    elif project.state == "onboarding":
        staging.reject(project, item_id)
    else:
        project.reject_pending(item_id)


def edit(project, item_id: str, title: str | None = None, summary: str | None = None):
    activity.log(project, "review", action="edit", id=item_id)
    if item_id.startswith("mrg_"):
        raise UserError("a merge proposal can only be approved or rejected")
    if project.state == "onboarding":
        return staging.edit(project, item_id, title, summary)
    return pending.edit(project, item_id, title, summary)
