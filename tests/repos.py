"""Builders for throwaway repositories used by the P3 tests."""
import subprocess
from pathlib import Path

# Built at runtime so no scanner sees a literal key in this file.
FAKE_SECRET = "sk-" + "live_" + "abcdefghijklmnop1234"
FAKE_PEM = "-----BEGIN RSA PRIVATE " + "KEY-----\nMIIEfake" + "FAKEFAKEFAKE\n-----END RSA PRIVATE " + "KEY-----\n"


def git(cwd, *args):
    r = subprocess.run(["git", "-c", "user.name=t", "-c", "user.email=t@t.io", *args], cwd=cwd,
                       capture_output=True, text=True)
    assert r.returncode == 0, r.stderr
    return r.stdout.strip()


def put(root: Path, rel: str, text: str) -> Path:
    p = Path(root) / rel
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(text, encoding="utf-8")
    return p


def make_repo(root: Path) -> Path:
    """A small Python storefront with history, an ADR, TODOs, and files that must never be read."""
    put(root, "README.md", "# Tailor Site\n\nA storefront for custom tailoring orders with live fitting appointments.\n\n## Install\n\npip install .\n")
    put(root, "pyproject.toml", '[project]\nname = "tailor-site"\ndescription = "Custom tailoring storefront"\n'
                                'dependencies = ["flask>=3", "sqlalchemy>=2"]\n')
    put(root, "src/tailor/__init__.py", "")
    put(root, "src/tailor/app.py", "from tailor.models import Order\nfrom tailor.pricing import total\nfrom tailor.api import routes\n"
                                   "# TODO: add rate limiting to the order endpoint\n\ndef main():\n    return routes, Order, total\n")
    put(root, "src/tailor/models.py", "class Order:\n    pass\n")
    put(root, "src/tailor/pricing.py", "from tailor.models import Order\n# FIXME: rounding bug in totals\n\ndef total(o):\n    return 0\n")
    put(root, "src/tailor/utils.py", "def noop():\n    return None\n")
    put(root, "src/tailor/api/__init__.py", "from tailor.models import Order\nroutes = []\n")
    put(root, "src/tailor/billing/__init__.py", "from tailor.models import Order\nfrom tailor.pricing import total\n")
    put(root, "tests/test_app.py", "from tailor.app import main\n\ndef test_main():\n    assert main()\n")
    put(root, ".gitignore", ".env\nbuild/\n*.log\n")
    put(root, ".env", f"API_KEY={FAKE_SECRET}\n")
    put(root, "deploy.pem", FAKE_PEM)
    put(root, "build/out.js", "// TODO: ignored one\n")
    put(root, ".brainignore", "legacy/\n")
    put(root, "legacy/old.py", "# TODO: legacy thing\n")
    git(root, "init", "-q")
    git(root, "add", "-A")
    git(root, "commit", "-q", "-m", "Initial commit")
    put(root, "docs/adr/0001-use-sqlite.md",
        "# 1. Use SQLite for local storage\n\n## Status\n\nAccepted\n\n## Decision\n\nWe use SQLite because the app is single-node and needs zero setup.\n")
    git(root, "add", "-A")
    git(root, "commit", "-q", "-m", "Switch to SQLite instead of Postgres")
    put(root, "src/tailor/pricing.py", "from tailor.models import Order\n# FIXME: rounding bug in totals\n\ndef total(o):\n    return 1\n")
    git(root, "add", "-A")
    git(root, "commit", "-q", "-m", "Revert pricing rounding change")
    return root
