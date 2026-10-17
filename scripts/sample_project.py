"""Builds the prepared sample project from PRD section 14: a recorded decision, a recorded failure linked to one
file, and an open task. Used by the P4 tests and by the manual per-editor conformance runs.

    python scripts/sample_project.py C:\\path\\to\\sample-shop
"""
import subprocess
import sys
from pathlib import Path

from brain.brief import write_brief
from brain.models import Edge, Node, new_id
from brain.paths import brain_home
from brain.project import Project
from brain.registry import Registry


def _git(folder, *args):
    subprocess.run(["git", "-c", "user.name=sample", "-c", "user.email=sample@example.com", *args], cwd=folder,
                   capture_output=True, check=True)


def build(folder: Path, name: str = "sample-shop", mode: str = "auto") -> Project:
    folder = Path(folder)
    for rel, text in {
        "README.md": "# Sample Shop\n\nAn online shop with a reliable checkout.\n",
        "src/shop/checkout.py": "def pay(order):\n    return retry(order)\n",
        "src/shop/cart.py": "def total(items):\n    return sum(items)\n",
        "tests/test_cart.py": "from shop.cart import total\n",
    }.items():
        (folder / rel).parent.mkdir(parents=True, exist_ok=True)
        (folder / rel).write_text(text, encoding="utf-8")
    _git(folder, "init", "-q")

    home = brain_home()
    reg = Registry.open(home, create=True)
    project = Project.create(home, reg, name, folder, mode)
    reg.close()
    project.set_state("active")

    comp = Node(id=new_id("Component"), type="Component", title="checkout", summary="Payment and order checkout.",
                status="confirmed", extra={"paths": ["src/shop"], "kind": "module"})
    nodes = [
        (Node(id=new_id("Project"), type="Project", title="Sample Shop", summary="Sample Shop: an online shop.",
              status="confirmed", extra={"goal": "Online shop with a reliable checkout", "stack": ["python"]}), []),
        (comp, []),
        (Node(id=new_id("Decision"), type="Decision", title="Use idempotency keys for payments",
              summary="Every payment call carries an idempotency key - retries must never double charge.",
              status="confirmed", extra={"choice": "idempotency keys", "reason": "retries must never double charge"}),
         [Edge("", comp.id, "TOUCHES")]),
        (Node(id=new_id("Failure"), type="Failure", title="Retrying payment on timeout double-charged customers",
              summary="Blind retry after a timeout charged some customers twice (tried: plain retry loop).",
              status="confirmed", source_refs=[{"path": "src/shop/checkout.py"}],
              extra={"tried": "plain retry loop on timeout", "symptom": "customers charged twice",
                     "fix": "send an idempotency key with every payment call", "severity": "critical"}),
         [Edge("", comp.id, "TOUCHES")]),
        (Node(id=new_id("Constraint"), type="Constraint", title="Never log card numbers",
              summary="Card numbers must never appear in logs.", status="confirmed",
              extra={"rule": "never log card numbers", "scope": "project"}), []),
        (Node(id=new_id("Task"), type="Task", title="Add payment retries",
              summary="Add payment retries [doing] next: add an idempotency key to the retry call", status="confirmed",
              extra={"state": "doing", "next_step": "add an idempotency key to the retry call"}),
         [Edge("", comp.id, "TOUCHES")]),
    ]
    project.add_many(nodes)
    write_brief(project)
    _git(folder, "add", "-A")  # commit last so .gitignore (written by Project.create) is part of the clean state
    _git(folder, "commit", "-q", "-m", "Initial commit")
    return project


if __name__ == "__main__":
    target = Path(sys.argv[1] if len(sys.argv) > 1 else "sample-shop").resolve()
    built = build(target)
    print(f"Sample project {built.name!r} built at {target} (state {built.state}, mode {built.mode}).")
    built.close()
