"""The `brain` command. Only this (and the viewer) can create, change the state of, or delete a project (R2)."""
import argparse
import json
import os
import sys
import traceback
from pathlib import Path

from brain import __version__, interview, onboarding, projects, review, staging
from brain.errors import BrainError, UserError
from brain.marker import find_marker, is_ignored, marker_in, read_marker, remote_hash, write_marker, ensure_gitignore
from brain.paths import brain_home, norm
from brain.project import MODES, Project
from brain.registry import Registry

HOOK_EVENTS = ("session-start", "pre-edit", "pre-compact", "session-end")


class _Parser(argparse.ArgumentParser):
    def error(self, message):  # usage errors are user errors: exit 1, not argparse's 2
        self.print_usage(sys.stderr)
        self.exit(1, f"error: {message}\n")


def _ask(prompt: str) -> str:
    try:
        return input(prompt).strip()
    except EOFError:
        raise UserError("a choice is needed but no input is available; pass the matching flag") from None


def _out(args, data: dict, text: str) -> None:
    print(json.dumps(data) if getattr(args, "json", False) else text)


def _require_project() -> Project:
    project = Project.open_from_cwd(Path.cwd())
    if project is None:
        raise UserError("this folder is not a Brain project (no .brain/project.toml)")
    return project


# ---- init ---------------------------------------------------------------------------------
def cmd_init(args) -> int:
    folder = Path.cwd().resolve()
    name = args.name or folder.name
    check = projects.inspect(folder)  # looks only; raises if the folder is already tracked or its marker is orphaned
    link_to = None  # registry row to link, or None to create a new project
    if check.same_marker:
        row = check.same_marker
        print(f"This folder carries the marker of project {row['name']!r}, known at: {', '.join(row['paths'])}")
        link_to = _choose(args, [row], "same project (add this folder) or a new project")
    elif check.candidates:
        print("Existing projects share this folder or git remote:")
        link_to = _choose(args, check.candidates, "link to one of them or create a new project")

    if link_to is not None:
        projects.link(folder, link_to)
        print(f"Linked this folder to {link_to['name']!r}.")
        return 0

    mode = "confirm"
    print(f"Folder: {folder}\nProject: {name}\nCapture mode: {mode}\nState after creation: onboarding")
    if not args.yes and _ask("Create this project? [y/N] ").lower() not in ("y", "yes"):
        print("Cancelled; nothing was written.")
        return 1
    if check.ignored:
        print("Removed the earlier 'brain ignore' mark for this folder.")
    project = projects.create(folder, name, mode=mode)
    print(f"Created {project.name!r} ({project.id}). Writes stay off until the draft is approved (onboarding).")
    try:
        return onboarding.start(project, folder, args.cap, _ask, args.yes, args.adopt)
    finally:
        project.close()


def _choose(args, rows: list[dict], what: str):
    """Return the chosen registry row, or None for 'new'. Never guesses (R6)."""
    if args.new:
        return None
    if args.link:
        if len(rows) != 1:
            raise UserError("several projects match; run without --link to choose")
        return rows[0]
    if args.yes:
        raise UserError(f"ambiguous: {what}. Pass --link or --new")
    for i, r in enumerate(rows, 1):
        print(f"  [{i}] {r['name']} ({r['id']})")
    answer = _ask(f"Choose a number to link, or 'n' for new: ").lower()
    if answer in ("n", "new"):
        return None
    if answer.isdigit() and 1 <= int(answer) <= len(rows):
        return rows[int(answer) - 1]
    raise UserError("not a valid choice")


# ---- read-only / state commands -------------------------------------------------------------------
def cmd_list(args) -> int:
    reg = Registry.open(brain_home())  # None if no registry yet: nothing is created
    rows = reg.list() if reg else []
    if reg:
        reg.close()
    if args.json:
        print(json.dumps(rows))
    elif not rows:
        print("No projects.")
    else:
        for r in rows:
            print(f"{r['name']:<24} {r['state']:<11} {r['id']}  {', '.join(r['paths'])}")
    return 0


def cmd_status(args) -> int:
    from brain import summary

    project = Project.open_from_cwd(Path.cwd())
    if project is None:
        _out(args, {"tracked": False}, "tracked: false")
        return 0
    st = summary.project_stats(project)
    data = {"tracked": True, "project": project.name, "id": project.id, "state": project.state,
            "capture_mode": project.mode, **st}
    _out(args, data, f"project: {data['project']} ({project.id})\nstate: {data['state']}  mode: {data['capture_mode']}\n"
                     f"nodes: {st['nodes']}  edges: {st['edges']}  clusters: {st['clusters']}  superseded: {st['superseded']}  "
                     f"pending: {st['pending']}  l0 tokens: {st['l0_tokens']}/{project.meta['caps']['l0']}")
    project.close()
    return 0


def cmd_pause(args) -> int:
    project = _require_project()
    if project.state != "active":
        raise UserError(f"only an active project can be paused (state is {project.state})")
    project.set_state("paused")
    print("Recording paused. Reading still works.")
    return 0


def cmd_resume(args) -> int:
    project = _require_project()
    if project.state != "paused":
        raise UserError(f"only a paused project can be resumed (state is {project.state})")
    project.set_state("active")
    print("Recording resumed.")
    return 0


def cmd_mode(args) -> int:
    project = _require_project()
    project.set_mode(args.mode)
    print(f"Capture mode: {args.mode}")
    return 0


def cmd_ignore(args) -> int:
    folder = Path.cwd().resolve()
    if marker_in(folder).is_file():
        raise UserError("this folder is a Brain project; use 'brain forget' instead")
    (folder / ".brain").mkdir(exist_ok=True)
    (folder / ".brain" / "ignore").write_text("", encoding="utf-8")
    print("This folder will never be tracked or suggested.")
    return 0


def cmd_rebuild(args) -> int:
    project = _require_project()
    result = project.rebuild(args.vector_store)
    project.close()
    print(f"Rebuilt: {result['nodes']} nodes, {result['edges']} edges.")
    for err in result["errors"]:
        print(f"  skipped: {err}", file=sys.stderr)
    return 1 if result["errors"] else 0


def cmd_forget(args) -> int:
    reg = Registry.open(brain_home())
    row = reg.get(args.project) if reg else None
    if row is None:
        raise UserError(f"no project named {args.project!r}")
    if not args.yes:
        typed = _ask(f"This deletes all memory for {row['name']!r}. Type its name to confirm: ")
        if typed != row["name"]:
            reg.close()
            raise UserError("name did not match; nothing was deleted")
    project = Project(brain_home(), row["id"], Path(row["paths"][0]) if row["paths"] else None)
    project.forget(reg)
    reg.close()
    print(f"Forgot {row['name']!r}.")
    return 0


def _onboarding_project() -> Project:
    project = _require_project()
    if project.state != "onboarding":
        project.close()
        raise UserError("this project is not in onboarding")
    return project


def cmd_plan(args) -> int:
    project = _onboarding_project()
    try:
        return onboarding.replan(project, project.folder, args.cap, _ask, args.yes)
    finally:
        project.close()


def cmd_stage(args) -> int:
    project = _require_project()
    try:
        raw = sys.stdin.read() if args.file == "-" else Path(args.file).read_text(encoding="utf-8")
        try:
            specs = json.loads(raw)
        except json.JSONDecodeError as e:
            raise UserError(f"not valid JSON: {e}") from e
        ids = staging.stage_specs(project, specs if isinstance(specs, list) else [specs])
        print(f"Staged {len(ids)} notes for review: {', '.join(ids)}" if ids else "Nothing to stage.")
        return 0
    except OSError as e:
        raise UserError(str(e)) from e
    finally:
        project.close()


def _interview_interactively(project) -> dict:
    answers: dict = {}
    for q in interview.questions(project):
        if q["answered"]:
            continue
        print(f"\n{q['text']}")
        if q["id"] == "failures":
            found = []
            while _ask("  Describe a failure, or press Enter to finish: ").strip():
                tried = _ask("    What was tried? ")
                found.append({"tried": tried, "symptom": _ask("    What went wrong? ")})
            if found:
                answers["failures"] = found
        elif q["id"] in ("offlimits", "notes"):
            lines = []
            while (line := _ask("  > ")):
                lines.append(line)
            if lines:
                answers[q["id"]] = lines
        else:
            line = _ask("  > ")
            if line:
                answers[q["id"]] = line
    return answers


def cmd_interview(args) -> int:
    project = _onboarding_project()
    try:
        if args.answers:
            try:
                answers = json.loads(Path(args.answers).read_text(encoding="utf-8"))
            except (OSError, json.JSONDecodeError) as e:
                raise UserError(f"cannot read answers: {e}") from e
        elif args.json:
            print(json.dumps(interview.questions(project)))
            return 0
        else:
            answers = _interview_interactively(project)
        made = interview.apply(project, answers)
        print(f"Recorded {len(made)} confirmed notes in the draft. Review them with 'brain review'.")
        return 0
    finally:
        project.close()


def _show(item: dict, n: int, total: int) -> None:
    print(f"\n[{n}/{total}] {item['type']} ({item['status']}): {item['title']}\n    {item['summary']}")


def cmd_review(args) -> int:
    project = _require_project()
    try:
        items = review.list_items(project)
        if args.list:
            print(json.dumps(items) if args.json else "\n".join(
                f"{i['id']}  {i['type']:<10} {i['status']:<9} {i['decision'] or 'undecided':<10} {i['title']}" for i in items)
                or "Nothing to review.")
            return 0
        todo = [i for i in items if i["decision"] != "approved"]
        if args.approve or args.reject:
            for item_id in args.approve or []:
                review.approve(project, item_id)
            for item_id in args.reject or []:
                review.reject(project, item_id)
            print(f"Approved {len(args.approve or [])}, rejected {len(args.reject or [])}.")
            return 0
        if args.approve_all:
            for i in todo:
                review.approve(project, i["id"])
            print(f"Approved {len(todo)} items.")
        else:
            bulk = False
            for n, item in enumerate(todo, 1):
                if bulk:
                    review.approve(project, item["id"])
                    continue
                _show(item, n, len(todo))
                while True:
                    choice = _ask("  [a]pprove  [e]dit  [r]eject  [s]kip  approve [A]ll rest  [q]uit: ")
                    if choice == "a":
                        review.approve(project, item["id"])
                    elif choice == "A":
                        review.approve(project, item["id"])
                        bulk = True
                    elif choice == "r":
                        review.reject(project, item["id"])
                    elif choice == "e":
                        review.edit(project, item["id"], _ask("    new title (Enter keeps): ") or None,
                                    _ask("    new summary (Enter keeps): ") or None)
                        continue
                    elif choice == "q":
                        return 0
                    elif choice != "s":
                        continue
                    break
        if project.state == "onboarding":
            left = [i for i in review.list_items(project) if i["decision"] != "approved"]
            if not left and (args.commit or _ask(f"All items decided. Commit and activate the project? [y/N] ").lower() in ("y", "yes")):
                if args.commit and not args.yes and _ask("Commit approved items and activate the project? [y/N] ").lower() not in ("y", "yes"):
                    return 1
                result = staging.commit(project)
                print(f"Committed {result['committed']} nodes. Project is active. Baseline: {result['baseline'][:12]}")
            elif left:
                print(f"{len(left)} items still undecided.")
        return 0
    finally:
        project.close()


def _maintain_summary(r: dict) -> str:
    if "skipped" in r:
        return f"Maintenance skipped: {r['skipped']}."
    c = r["clusters"]
    return (f"Maintenance: embedder {r['embedder']} ({r['embedded']} embedded), {c['total']} clusters ({c['recomputed']} recomputed), "
            f"{r['merged']} merged, {r['proposed']} proposed, {r['decayed']} decayed, {r['archived']} archived, "
            f"{r['stale']} newly stale, {r['contradictions']} contradictions, {r['access_folded']} reads folded.")


def cmd_refresh(args) -> int:
    from brain import worker

    project = _require_project()
    try:
        r = project.refresh()
        print(f"Refreshed: {r['added']} new nodes, {r['stale']} newly stale. Files: +{r['files_added']} -{r['files_removed']} ~{r['files_changed']}.")
        print(_maintain_summary(worker.maintain(project)))  # PRD section 11: the worker also runs after refresh
        return 0
    finally:
        project.close()


def _project_by_id(project_id: str) -> Project:
    """For background runs started by the MCP server, which may have no folder to resolve a marker from."""
    reg = Registry.open(brain_home())
    row = reg.get(project_id) if reg else None
    if reg:
        reg.close()
    if row is None or row["id"] != project_id:
        raise UserError(f"no project with id {project_id}")
    folder = next((Path(p) for p in row["paths"] if marker_in(Path(p)).is_file()), None)
    return Project(brain_home(), project_id, folder)


def cmd_maintain(args) -> int:
    from brain import worker

    project = _project_by_id(args.project_id) if args.project_id else _require_project()
    try:
        result = worker.maintain(project)
        print(json.dumps(result) if args.json else _maintain_summary(result))
        return 0
    finally:
        project.close()


def cmd_doctor(args) -> int:
    from brain import checks

    project = _require_project()
    try:
        report = checks.report(project)
    finally:
        project.close()
    if args.json:
        print(json.dumps(report))
        return 0
    print(f"Doctor report for {report['project']} (state {report['state']})")
    sections = (("stale", "Stale notes", lambda i: f"{i['id']}  {i['title']} ({i['reason']}: {i['path']})"),
                ("contradictions", "Contradictions", lambda i: f"{i['a_title']!r} ({i['a_choice']}) vs {i['b_title']!r} ({i['b_choice']})"),
                ("orphans", "Orphans", lambda i: f"{i['id']}  {i['title']}"),
                ("cap_violations", "Token-cap violations", lambda i: f"{i['kind']} {i.get('id') or ''}".strip()),
                ("merge_proposals", "Merge proposals", lambda i: f"{i['id']}  {i['drop']} into {i['keep']} (similarity {i['similarity']})"))
    clean = True
    for key, title, fmt in sections:
        if report[key]:
            clean = False
            print(f"\n{title} ({len(report[key])})")
            for item in report[key][:20]:
                print(f"  - {fmt(item)}" + (f"\n      -> {item['action']}" if item.get("action") else ""))
    if clean:
        print("\nNothing needs attention.")
    return 0


def cmd_brief(args) -> int:
    from brain import brief
    from brain.tokens import count_tokens

    project = _require_project()
    try:
        cap = project.meta["caps"]["l0"]
        text, kept, _ = brief.build_l0(project, cap)
        if args.json:
            print(json.dumps({"items": kept, "tokens": count_tokens(text), "cap": cap}))
        else:
            print("\n".join(kept))
            print(f"-- {count_tokens(text)} tokens of {cap}")
        return 0
    finally:
        project.close()


def cmd_search(args) -> int:
    """The same search an agent runs, with the same caps."""
    from brain import tools

    project = _require_project()
    try:
        answer = tools.search(project, args.query, [args.kind] if args.kind else None, args.k, args.history)
    finally:
        project.close()
    data = json.loads(answer)
    if "error" in data:
        raise UserError(data["error"])
    if args.json:
        print(answer)
        return 0
    for item in data["items"]:
        print(f"[{item['type']}] {item['title']} - {item['summary']}  ({item['id']})")
    if not data["items"]:
        print("No matches.")
    print(f"-- {data['tokens']} tokens, {data['more_available']} more available")
    return 0


def cmd_export(args) -> int:
    from brain import exports

    project = _require_project()
    try:
        name = project.name
        if args.format == "json":
            out = Path(args.out) if args.out else Path.cwd() / f"{name}-export.json"
            exports.write_json(project, out, args.force)
        else:
            out = Path(args.out) if args.out else Path.cwd() / f"{name}-export"
            exports.write_md(project, out, args.force)
        print(f"Exported {name!r} ({project.counts()['nodes']} nodes) to {out}")
        return 0
    finally:
        project.close()


def cmd_promote(args) -> int:
    from brain import lessons

    project = _require_project()
    try:
        if args.list:
            found = lessons.list_lessons()
            if args.json:
                print(json.dumps(found))
            else:
                print("\n".join(f"{l['id']}  {l['type']:<10} {l['title']}" for l in found) or "No personal lessons yet.")
            return 0
        if args.pull:
            node = lessons.pull(project, args.pull)
            print(f"Queued the lesson as {node.id}; approve it with 'brain review'.")
            return 0
        if not args.node_id:
            raise UserError("give a node id to promote, or use --list or --pull ID")
        path, already = lessons.promote(project, args.node_id)
        print(f"{args.node_id} is already in your personal lessons." if already else f"Copied to your personal lessons: {path}")
        return 0
    finally:
        project.close()


def cmd_view(args) -> int:
    from brain import viewer

    reg = Registry.open(brain_home())  # read-only: a missing registry means there is nothing to show (R1)
    rows = reg.list() if reg else []
    if reg:
        reg.close()
    if not rows:
        raise UserError("no projects are registered yet; run 'brain init' in a project folder first")
    marker = find_marker(Path.cwd())
    current = read_marker(marker)["id"] if marker else None
    try:
        server = viewer.make_server(args.port, current=current)
    except OSError as e:
        raise UserError(f"port {args.port} is in use or not allowed ({e.strerror or e}); use --port 0 for any free port") from e
    url = viewer.url_for(server)
    print(f"Graph viewer: {url}", flush=True)
    print("Bound to 127.0.0.1 only. The token in the address is needed for every request. Press Ctrl+C to stop.", flush=True)
    if args.no_serve:
        server.server_close()
        return 0
    if args.open:
        import webbrowser
        webbrowser.open(url)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()
    return 0


def cmd_use(args) -> int:
    """Set the project for editors with no folder (the Claude app). Only read by `brain mcp --active`."""
    from brain.fsutil import atomic_write
    from brain.server import active_project_file

    reg = Registry.open(brain_home())
    row = reg.get(args.name) if reg else None
    if reg:
        reg.close()
    if row is None:
        raise UserError(f"no project named {args.name!r}")
    atomic_write(active_project_file(), row["id"])
    print(f"Active project for folderless editors: {row['name']}")
    return 0


def cmd_mcp(args) -> int:
    from brain.server import Router, run_stdio

    run_stdio(Router(project_arg=args.project, use_active=args.active, source=args.source))
    return 0


def _read_stdin_json(timeout: float = 2.0) -> dict:
    """Editors pipe a JSON payload to hooks. Read it without ever hanging on an interactive or silent stdin."""
    import threading

    if sys.stdin is None or sys.stdin.isatty():
        return {}
    box: list[str] = []

    def read() -> None:
        try:
            box.append(sys.stdin.read())
        except (OSError, ValueError):
            pass  # closed or captured stdin: no payload

    reader = threading.Thread(target=read, daemon=True)
    reader.start()
    reader.join(timeout)
    try:
        data = json.loads(box[0]) if box and box[0].strip() else {}
    except json.JSONDecodeError:
        return {}
    return data if isinstance(data, dict) else {}


def cmd_hook(args) -> int:
    """Silent in untracked folders (R1). Hooks must never break the editor, so refused work is just not done."""
    from brain import hooks

    out = hooks.run(args.event, _read_stdin_json(), args.path, args.format, source=args.source)
    if out:
        sys.stdout.write(out if out.endswith("\n") else out + "\n")
    return 0


def cmd_integrate(args) -> int:
    from brain import integrate

    project = _require_project()
    try:
        folder = project.folder
        plan = integrate.build_plan(args.editor, folder, project=project, with_hooks=args.with_hooks,
                                    global_=args.global_, config_path=args.config_path)
        if plan.snippet:
            print(plan.snippet)
        if not plan.changes and not plan.actions:
            if not plan.snippet:
                print(f"Brain is already up to date for {args.editor}.")
            for note in plan.notes:
                print(f"  - {note}")
            return 0
        print(integrate.diff(plan, folder.resolve()))
        for what, _ in plan.actions:
            print(f"Also: {what}")
        if not args.yes and _ask("Apply these changes? [y/N] ").lower() not in ("y", "yes"):
            print("Nothing written.")
            return 1
        integrate.apply(plan)
        print("Wrote: " + ", ".join(str(c.path) for c in plan.changes))
        print("Still to do by hand:")
        for note in plan.notes:
            print(f"  - {note}")
        return 0
    finally:
        project.close()


def cmd_connect(args) -> int:
    """Connect every editor found on this computer in one step (the shortcut for several `brain integrate` runs)."""
    from brain import integrate

    project = _require_project()
    try:
        plans = integrate.connect_plans(project, args.editor or None)
        if not plans:
            print("No supported editor was found. Name one: brain connect --editor claude-code")
            return 1
        for editor, plan in plans:
            print(f"== {editor}")
            print(integrate.diff(plan, project.folder.resolve()) if plan.changes else "  already up to date")
            for what, _ in plan.actions:
                print(f"Also: {what}")
            if plan.blocked:
                print(f"  SKIPPED: {plan.blocked}")
        todo = [(e, p) for e, p in plans if (p.changes or p.actions) and not p.blocked]
        if not todo:
            return 0
        if not args.yes and _ask("Apply all of these? [y/N] ").lower() not in ("y", "yes"):
            print("Nothing written.")
            return 1
        for editor, plan in todo:
            integrate.apply(plan)
            print(f"Connected {editor}.")
        print("Restart the editor (the Claude app: quit it fully) so it picks Brain up.")
        return 0
    finally:
        project.close()


def cmd_add_folder(args) -> int:
    project = _require_project()
    try:
        out = projects.add_folder(project, Path(args.folder), scan=not args.no_scan)
        print(f"Added {out['folder']} to {project.name!r}.")
        if out["scanned"]:
            print(f"Scanned it: {out['notes_added']} new notes (marked scanned).")
        else:
            print("Not scanned." if args.no_scan else "Not scanned: the project is not active yet.")
        return 0
    finally:
        project.close()


def _size(n: int) -> str:
    return f"{n / 1_000_000:.1f} MB" if n >= 1_000_000 else f"{max(1, n // 1000)} KB"


def cmd_backup(args) -> int:
    from brain import backup

    if args.if_due:
        done = backup.run_if_due()
        print(f"Backed up to {done}" if done else "No backup is due yet (the last one is less than 7 days old).")
        return 0
    print(f"Backed up to {backup.create()}")
    return 0


def cmd_backups(args) -> int:
    from brain import backup

    found = backup.list_backups()
    if not found:
        print("No backups yet. Run: brain backup")
    for b in found:
        names = ", ".join(p["name"] for p in b["projects"]) or "-"
        print(f"{b['name']}  {_size(b['size'])}  {(b['created'] or '?')[:16]}  projects: {names}" + ("" if b["ok"] else "  DAMAGED"))
    print(f"Folder: {backup.backups_dir()}")
    return 0


def cmd_restore(args) -> int:
    from brain import backup

    out = backup.restore(args.backup, project_ids=args.project or None, replace=args.replace)
    for key, label in (("restored", "Restored"), ("replaced", "Replaced"), ("skipped", "Skipped (already exists; use --replace)")):
        if out[key]:
            print(f"{label}: {', '.join(out[key])}")
    if out["safety_backup"]:
        print(f"What was there before is saved in {out['safety_backup']}.")
    if not (out["restored"] or out["replaced"]):
        print("Nothing was restored.")
    return 0


# ---- wiring -----------------------------------------------------------------------------------------
def build_parser() -> argparse.ArgumentParser:
    p = _Parser(prog="brain", description="Local per-project memory for AI editors.")
    p.add_argument("--version", action="version", version=__version__)
    sub = p.add_subparsers(dest="cmd", required=True, parser_class=_Parser)

    s = sub.add_parser("init", help="start tracking the current folder")
    s.add_argument("--name")
    s.add_argument("--yes", action="store_true")
    s.add_argument("--link", action="store_true", help="link to the matching existing project")
    s.add_argument("--new", action="store_true", help="create a new project even if one matches")
    s.add_argument("--cap", type=int, default=onboarding.DEFAULT_CAP, help="token cap for the reading plan")
    s.add_argument("--adopt", action="append", metavar="NOTES", help="also pull inferred notes from this .md/.txt file (repeatable)")
    s.set_defaults(func=cmd_init)

    s = sub.add_parser("plan", help="(re)write the onboarding reading plan")
    s.add_argument("--cap", type=int, default=onboarding.DEFAULT_CAP)
    s.add_argument("--yes", action="store_true", help="trim to the cap without asking")
    s.set_defaults(func=cmd_plan)

    s = sub.add_parser("stage", help="stage agent-proposed notes during onboarding")
    s.add_argument("--file", required=True, help="JSON list of notes, or - for stdin")
    s.set_defaults(func=cmd_stage)

    s = sub.add_parser("interview", help="the onboarding questions")
    s.add_argument("--json", action="store_true", help="print the questions")
    s.add_argument("--answers", metavar="FILE", help="JSON object of answers")
    s.set_defaults(func=cmd_interview)

    s = sub.add_parser("review", help="approve, edit or reject the draft or pending notes")
    s.add_argument("--list", action="store_true")
    s.add_argument("--json", action="store_true")
    s.add_argument("--approve-all", action="store_true")
    s.add_argument("--approve", action="append", metavar="ID", help="approve one item (repeatable)")
    s.add_argument("--reject", action="append", metavar="ID", help="reject one item (repeatable)")
    s.add_argument("--commit", action="store_true", help="commit when everything is decided")
    s.add_argument("--yes", action="store_true")
    s.set_defaults(func=cmd_review)

    sub.add_parser("refresh", help="rescan changes since the baseline").set_defaults(func=cmd_refresh)

    s = sub.add_parser("maintain", help="run background maintenance now: embed, cluster, merge, decay, archive")
    s.add_argument("--json", action="store_true")
    s.add_argument("--project-id", help=argparse.SUPPRESS)  # used by the MCP server's idle timer
    s.set_defaults(func=cmd_maintain)

    s = sub.add_parser("doctor", help="report stale notes, contradictions, orphans and token-cap violations")
    s.add_argument("--json", action="store_true")
    s.set_defaults(func=cmd_doctor)
    s = sub.add_parser("brief", help="print the L0 briefing and its token count")
    s.add_argument("--json", action="store_true")
    s.set_defaults(func=cmd_brief)

    s = sub.add_parser("search", help="run the same search an agent would run, with the same caps")
    s.add_argument("query")
    s.add_argument("--kind", help="only this node type, e.g. Failure")
    s.add_argument("-k", type=int, default=5, help="how many results (1 to 10)")
    s.add_argument("--history", action="store_true", help="include superseded notes")
    s.add_argument("--json", action="store_true")
    s.set_defaults(func=cmd_search)

    s = sub.add_parser("export", help="write a portable copy of this project")
    s.add_argument("--format", choices=("md", "json"), default="md")
    s.add_argument("--out", help="file (json) or folder (md); default: ./<name>-export[.json]")
    s.add_argument("--force", action="store_true", help="replace an existing file, or a previous Brain export folder")
    s.set_defaults(func=cmd_export)

    s = sub.add_parser("promote", help="copy one node into your personal lessons space")
    s.add_argument("node_id", nargs="?")
    s.add_argument("--list", action="store_true", help="list personal lessons")
    s.add_argument("--pull", metavar="LESSON_ID", help="queue a personal lesson in this project for review")
    s.add_argument("--json", action="store_true")
    s.set_defaults(func=cmd_promote)

    s = sub.add_parser("list", help="all registered projects")
    s.add_argument("--json", action="store_true")
    s.set_defaults(func=cmd_list)

    s = sub.add_parser("status", help="state and counts of this folder's project")
    s.add_argument("--json", action="store_true")
    s.set_defaults(func=cmd_status)

    sub.add_parser("pause", help="stop recording").set_defaults(func=cmd_pause)
    sub.add_parser("resume", help="restart recording").set_defaults(func=cmd_resume)

    s = sub.add_parser("mode", help="choose whether agent notes wait for approval")
    s.add_argument("mode", choices=MODES)
    s.set_defaults(func=cmd_mode)

    sub.add_parser("ignore", help="never track or suggest this folder").set_defaults(func=cmd_ignore)
    s = sub.add_parser("rebuild", help="rebuild graph and vectors from the markdown mirror")
    s.add_argument("--vector-store", choices=("lance", "sqlite-vec"), help="also switch this project's vector backend")
    s.set_defaults(func=cmd_rebuild)

    s = sub.add_parser("forget", help="delete a project's store and marker")
    s.add_argument("project")
    s.add_argument("--yes", action="store_true")
    s.set_defaults(func=cmd_forget)

    s = sub.add_parser("view", help="start the local graph viewer")
    s.add_argument("--port", type=int, default=0, help="port on 127.0.0.1 (default: any free port)")
    s.add_argument("--open", action="store_true", help="open the address in your default browser")
    s.add_argument("--no-serve", action="store_true", help=argparse.SUPPRESS)
    s.set_defaults(func=cmd_view)

    s = sub.add_parser("use", help="set the project for editors with no folder (Claude app)")
    s.add_argument("name")
    s.set_defaults(func=cmd_use)

    s = sub.add_parser("mcp", help="run the MCP server on stdio")
    s.add_argument("--project", help="serve this project instead of resolving it from the working directory")
    s.add_argument("--active", action="store_true", help="serve the project set by 'brain use' (folderless editors)")
    s.add_argument("--source", default="claude-code", choices=("claude-code", "cursor", "antigravity", "claude-app"),
                   help="which editor is writing, recorded on new notes")
    s.set_defaults(func=cmd_mcp)

    s = sub.add_parser("hook", help="internal entry point for editor hooks")
    s.add_argument("event", choices=HOOK_EVENTS)
    s.add_argument("path", nargs="?")
    s.add_argument("--format", choices=("claude", "cursor"), default="claude", help="how to hand text back to the editor")
    s.add_argument("--source", default="claude-code", choices=("claude-code", "cursor", "antigravity", "claude-app"))
    s.set_defaults(func=cmd_hook)

    s = sub.add_parser("integrate", help="write per-project editor config and instructions")
    s.add_argument("editor", choices=("claude-code", "cursor", "antigravity", "claude-app"))
    s.add_argument("--yes", action="store_true", help="apply without asking")
    s.add_argument("--with-hooks", action="store_true", help="cursor: also add the sessionStart hook")
    s.add_argument("--global", dest="global_", action="store_true", help="claude-app: write the app's global config")
    s.add_argument("--config-path", help="claude-app: use this config file instead of the default location")
    s.set_defaults(func=cmd_integrate)

    s = sub.add_parser("add-folder", help="add another folder to this project")
    s.add_argument("folder")
    s.add_argument("--no-scan", action="store_true", help="link the folder without scanning it for notes")
    s.set_defaults(func=cmd_add_folder)

    s = sub.add_parser("backup", help="back up all projects to a zip in ~/.brain/backups")
    s.add_argument("--if-due", action="store_true", help="only if the last backup is a week old or more")
    s.set_defaults(func=cmd_backup)

    s = sub.add_parser("backups", help="list backups")
    s.set_defaults(func=cmd_backups)

    s = sub.add_parser("restore", help="restore projects from a backup (a file, a name, or 'latest')")
    s.add_argument("backup")
    s.add_argument("--project", action="append", help="restore only this project id (repeatable)")
    s.add_argument("--replace", action="store_true", help="overwrite projects that already exist (they are backed up first)")
    s.set_defaults(func=cmd_restore)

    s = sub.add_parser("connect", help="connect every editor found on this computer, in one step")
    s.add_argument("--editor", action="append", choices=("claude-code", "cursor", "antigravity", "claude-app"),
                   help="connect only this editor (repeatable) instead of detecting")
    s.add_argument("--yes", action="store_true", help="apply without asking")
    s.set_defaults(func=cmd_connect)
    return p


def _harden_streams() -> None:
    """A narrow console (cp1252) must never turn a note's arrow or emoji into a crash: replace what cannot be shown."""
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(errors="replace")
        except (AttributeError, ValueError, OSError):
            pass


def main(argv=None) -> int:
    _harden_streams()
    try:
        args = build_parser().parse_args(argv)
    except SystemExit as e:  # argparse: --help and --version exit 0, a usage error exits 1
        return e.code if isinstance(e.code, int) else 1
    try:
        return args.func(args) or 0
    except BrainError as e:
        label = "refused" if e.exit_code == 2 else "error"
        print(f"{label}: {e}", file=sys.stderr)
        return e.exit_code
    except KeyboardInterrupt:
        print("interrupted", file=sys.stderr)
        return 130
    except Exception as e:  # a bug is one clean line, not a wall of traceback, unless asked for
        if os.environ.get("BRAIN_DEBUG"):
            traceback.print_exc()
        print(f"internal error: {type(e).__name__}: {e}. Set BRAIN_DEBUG=1 for the full trace.", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
