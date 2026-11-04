import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).parent.parent / "scripts"))


@pytest.fixture(autouse=True)
def no_ollama(monkeypatch):
    """Tests never probe a real Ollama on the developer's machine; the fake-server tests turn this back on."""
    monkeypatch.setenv("BRAIN_NO_OLLAMA", "1")


@pytest.fixture
def home(tmp_path, monkeypatch):
    """BRAIN_HOME pointing at a directory that does not exist yet."""
    h = tmp_path / "brainhome"
    monkeypatch.setenv("BRAIN_HOME", str(h))
    return h


@pytest.fixture(autouse=True)
def _never_touch_real_editor_configs(tmp_path_factory, monkeypatch):
    """Antigravity's MCP config is a global file; no test may write the real one."""
    monkeypatch.setenv("BRAIN_ANTIGRAVITY_CONFIG", str(tmp_path_factory.mktemp("antigravity") / "mcp_config.json"))


@pytest.fixture
def work(tmp_path):
    d = tmp_path / "work"
    d.mkdir()
    return d


@pytest.fixture
def make_project(home):
    """Factory: create a project for a folder, active by default."""
    from brain.project import Project
    from brain.registry import Registry

    opened = []

    def factory(folder, name="demo", activate=True):
        reg = Registry.open(home, create=True)
        p = Project.create(home, reg, name=name, folder=folder)
        reg.close()
        if activate:
            p.set_state("active")
        opened.append(p)
        return p

    yield factory
    for p in opened:
        p.close()


def decision(title="Use SQLite", summary="We chose SQLite for storage.", **extra):
    from brain.models import Node, new_id

    return Node(
        id=new_id("Decision"),
        type="Decision",
        title=title,
        summary=summary,
        status="confirmed",
        extra={"choice": "SQLite", "reason": "boring", **extra},
    )
