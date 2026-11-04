"""ProjectBrain.exe: the tray, the window and the local viewer in one process.

Closing the window hides it to the tray; Quit in the tray menu exits. Editors never depend on this process: they start
`brain.exe` themselves.
"""
import argparse
import json
import sys
import threading
import time
from pathlib import Path


def parse_args(argv=None):
    p = argparse.ArgumentParser(prog="ProjectBrain", description="Project Brain desktop app")
    p.add_argument("--background", action="store_true", help="start hidden in the tray")
    p.add_argument("--selftest", action="store_true", help="open the window, check the bridge, write --result, exit")
    p.add_argument("--result", help="where --selftest writes its JSON result")
    p.add_argument("--wizard", help="with --selftest: a project folder to add through the window's bridge, start to finish")
    p.add_argument("--shots", help="with --selftest: a folder to save a screenshot of every screen into")
    return p.parse_args(argv)


def _icon_image():
    from PIL import Image, ImageDraw

    img = Image.new("RGBA", (64, 64), (0, 0, 0, 0))
    d = ImageDraw.Draw(img)
    d.ellipse((4, 4, 60, 60), fill=(31, 41, 55, 255))
    for x, y in ((20, 22), (44, 20), (32, 44)):
        d.ellipse((x - 6, y - 6, x + 6, y + 6), fill=(96, 165, 250, 255))
    d.line((20, 22, 44, 20, 32, 44, 20, 22), fill=(147, 197, 253, 255), width=3)
    return img


def _js_call(window, call: str, wait: float = 60.0):
    """Run a bridge call from JavaScript (as the screens do) and return its JSON result."""
    window.evaluate_js(f"window.__r = null; {call}.then(function (r) {{ window.__r = r; }})")
    end = time.time() + wait
    while time.time() < end:
        got = window.evaluate_js("window.__r")
        if got:
            return got
        time.sleep(0.1)
    raise TimeoutError(call)


def _wizard(window, folder: str) -> dict:
    """The Add-project flow through the real bridge: scan, interview, approve everything, commit, plan an editor."""
    api = "window.pywebview.api"
    created = _js_call(window, f"{api}.create_project({json.dumps(folder)}, 'wizard-test')")
    pid = created["project"]["id"]
    asked = _js_call(window, f"{api}.interview_questions({json.dumps(pid)})")
    answered = _js_call(window, f"{api}.interview_answer({json.dumps(pid)}, {{goal: 'Check the wizard end to end'}})")
    items = _js_call(window, f"{api}.review_items({json.dumps(pid)})")["items"]
    for item in items:
        _js_call(window, f"{api}.review_decide({json.dumps(pid)}, {json.dumps(item['id'])}, 'approve')")
    done = _js_call(window, f"{api}.commit({json.dumps(pid)})")
    plan = _js_call(window, f"{api}.plan_integration({json.dumps(pid)}, 'claude-code')")
    listed = _js_call(window, f"{api}.list_projects()")
    row = next(p for p in listed["projects"] if p["id"] == pid)
    steps = {"created": created, "questions": asked, "answered": answered, "committed": done, "planned": plan}
    return {"ok": all(v.get("ok") for v in steps.values()) and row["state"] == "active" and bool(plan.get("changes")),
            "project": pid, "notes": done.get("committed"), "state": row["state"]}


def _screenshots(window, folder: Path) -> list[str]:
    """Click through every tab and save what the window shows (Windows screen grab of the window's rectangle)."""
    from PIL import ImageGrab

    folder.mkdir(parents=True, exist_ok=True)
    window.on_top = True  # a screen grab sees whatever is in front, so keep this window there while grabbing
    saved = []
    for tab in ("projects", "add", "connect", "health", "settings", "graph", "review", "doctor", "brief"):
        window.evaluate_js(f"document.getElementById('tabbtn-{tab}').click()")
        time.sleep(1.2)
        shot = ImageGrab.grab(bbox=(window.x, window.y, window.x + window.width, window.y + window.height))
        path = folder / f"{tab}.png"
        shot.save(path)
        saved.append(str(path))
    window.on_top = False
    return saved


def run(args) -> int:
    import webview

    from brain import viewer

    from . import autostart, single_instance
    from .api import AppApi
    from .tray import Tray
    from .watcher import ReviewWatcher

    if not args.selftest and not single_instance.acquire():
        single_instance.wake_first()
        return 0

    server = viewer.make_server()
    threading.Thread(target=server.serve_forever, name="brain-viewer", daemon=True).start()
    api = AppApi()
    window = webview.create_window("Project Brain", viewer.url_for(server), js_api=api, width=1200, height=800,
                                   hidden=args.background and not args.selftest)
    api._attach(window)
    quitting = threading.Event()
    pending = {"n": 0}

    def show():
        window.show()
        window.restore()

    def on_closing():
        if quitting.is_set() or args.selftest:
            return True
        window.hide()  # close-to-tray
        return False

    def quit_app():
        quitting.set()
        window.destroy()

    window.events.closing += on_closing
    tray = None
    watcher = None
    if not args.selftest:
        def toggle_autostart():
            api.set_autostart(not autostart.is_enabled())
            tray.refresh(pending["n"])

        tray = Tray(_icon_image(), {"open": show, "autostart": toggle_autostart, "quit": quit_app},
                    lambda: (pending["n"], autostart.is_enabled()))

        def on_pending(total, _per_project):
            if total > pending["n"]:
                tray.notify(f"{total} note{'s' if total != 1 else ''} waiting for review")
            pending["n"] = total
            tray.refresh(total)

        watcher = ReviewWatcher(on_pending)

        def weekly_backup():
            from brain import backup

            while not quitting.wait(1800 if backup_checked.get("done") else 20):  # first check shortly after start, then twice an hour
                backup_checked["done"] = True
                try:
                    made = backup.run_if_due()
                except Exception:  # nosec B110 - a failed backup is retried at the next check
                    made = None
                if made:
                    tray.notify(f"Weekly backup saved: {made.name}")

        backup_checked: dict = {}
        threading.Thread(target=weekly_backup, name="brain-backup", daemon=True).start()

        def listen_for_second_launch():
            while not quitting.is_set():
                if single_instance.wait_for_wake(timeout=1.0):
                    show()

        threading.Thread(target=listen_for_second_launch, name="brain-wake", daemon=True).start()
        tray.start()
        watcher.start()

    outcome = {"ok": False}

    def selftest():
        try:
            window.events.loaded.wait(30)
            kind = window.evaluate_js("typeof window.pywebview.api.list_projects")
            window.evaluate_js("window.__selftest = null; window.pywebview.api.list_projects().then(function (r) { window.__selftest = r; })")
            listed = None
            for _ in range(100):
                listed = window.evaluate_js("window.__selftest")
                if listed:
                    break
                time.sleep(0.1)
            if args.wizard:
                outcome["wizard"] = _wizard(window, args.wizard)
            if args.shots:
                outcome["shots"] = _screenshots(window, Path(args.shots))
            time.sleep(1.0)
            screens = window.evaluate_js("document.getElementById('tabbtn-projects').hidden === false")  # shell.js ran
            outcome.update(screens=screens)
            outcome.update(ok=kind == "function" and bool(screens) and bool(listed and listed.get("ok")) and (not args.wizard or outcome["wizard"]["ok"]),
                           bridge=kind, listed=listed)
        except Exception as e:
            outcome.update(ok=False, error=f"{type(e).__name__}: {e}")
        finally:
            if args.result:
                Path(args.result).write_text(json.dumps(outcome), encoding="utf-8")
            window.destroy()

    try:
        webview.start(selftest if args.selftest else None)
    finally:
        if watcher:
            watcher.stop()
        if tray:
            tray.stop()
        server.shutdown()
        if not args.selftest:
            single_instance.release()
    return 0 if (outcome["ok"] or not args.selftest) else 1


def main(argv=None) -> int:
    return run(parse_args(argv))


if __name__ == "__main__":
    sys.exit(main())
