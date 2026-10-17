"""The desktop app's Windows plumbing: autostart, single instance, the review watcher, tray menu and startup flags."""
import sys
import threading
import time
import uuid

import pytest

from brain import tools
from sample_project import build as build_sample

windows_only = pytest.mark.skipif(sys.platform != "win32", reason="Windows registry and named mutexes")


@pytest.fixture
def run_key():
    """A throwaway registry key instead of the real HKCU Run key."""
    import winreg

    path = f"Software\\ProjectBrainTest-{uuid.uuid4().hex}\\Run"
    yield path
    try:
        winreg.DeleteKey(winreg.HKEY_CURRENT_USER, path)
        winreg.DeleteKey(winreg.HKEY_CURRENT_USER, path.rsplit("\\", 1)[0])
    except OSError:
        pass


@windows_only
def test_autostart_adds_and_removes_one_registry_value(run_key):
    from brain_app import autostart

    exe = r"C:\Program Files\Project Brain\ProjectBrain.exe"
    assert not autostart.is_enabled(key_path=run_key)
    autostart.enable(exe, key_path=run_key)
    assert autostart.is_enabled(key_path=run_key)
    assert autostart.current_command(key_path=run_key) == f'"{exe}" --background'
    autostart.enable(exe, key_path=run_key)  # twice is the same as once
    autostart.disable(key_path=run_key)
    autostart.disable(key_path=run_key)  # and removing what is not there is fine
    assert not autostart.is_enabled(key_path=run_key)


@windows_only
def test_only_one_copy_runs_and_the_second_wakes_the_first():
    from brain_app import single_instance

    name = f"ProjectBrainTest-{uuid.uuid4().hex}"
    first = single_instance.acquire(name)
    assert first is True
    assert single_instance.acquire(name) is False  # a second copy is told it is not first
    woke = []
    waiter = threading.Thread(target=lambda: woke.append(single_instance.wait_for_wake(name, timeout=5)))
    waiter.start()
    time.sleep(0.3)
    assert single_instance.wake_first(name) is True
    waiter.join(6)
    assert woke == [True]
    single_instance.release(name)


def test_the_watcher_counts_what_waits_for_review_per_project(home, tmp_path):
    from brain_app.watcher import ReviewWatcher

    a, b = build_sample(tmp_path / "a", name="alpha"), build_sample(tmp_path / "b", name="beta")
    a.set_mode("confirm")
    tools.record_decision(a, "Use Redis", "Redis", "fast lookups")
    tools.record_decision(a, "Use Kafka", "Kafka", "streaming")
    seen = []
    watcher = ReviewWatcher(lambda total, per_project: seen.append((total, dict(per_project))), interval=0.05)
    assert watcher.poll_once() == {a.id: 2}  # projects with nothing waiting are left out
    assert watcher.total == 2
    watcher.start()
    time.sleep(0.4)
    tools.record_decision(a, "Use Nats", "Nats", "light")
    time.sleep(0.5)
    watcher.stop()
    assert seen and seen[0][0] == 2 and seen[-1] == (3, {a.id: 3})
    assert len(seen) == 2  # called when the number changed, not on every poll
    a.close(), b.close()


def test_the_watcher_survives_a_broken_project(home, tmp_path):
    import shutil

    from brain_app.watcher import ReviewWatcher

    p = build_sample(tmp_path / "shop")
    p.close()
    shutil.rmtree(p.dir)  # the store vanished while the registry still lists it
    assert ReviewWatcher(lambda *_: None).poll_once() == {}


def test_the_tray_menu_reflects_state():
    from brain_app.tray import menu_model

    idle = menu_model(pending=0, autostart=False)
    busy = menu_model(pending=3, autostart=True)
    labels = [i["label"] for i in idle]
    assert labels[0] == "Open Project Brain" and labels[-1] == "Quit"
    assert next(i for i in busy if i["id"] == "autostart")["checked"] is True
    assert next(i for i in idle if i["id"] == "autostart")["checked"] is False
    assert "3 notes waiting for review" in [i["label"] for i in busy] and "Nothing waiting for review" in labels


def test_startup_flags():
    from brain_app.main import parse_args

    assert parse_args([]).background is False and parse_args(["--background"]).background is True
    s = parse_args(["--selftest", "--result", "r.json"])
    assert s.selftest and s.result == "r.json"
