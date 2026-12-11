# Project Brain

By **Agnialto**. Local memory for AI coding sessions.

**New here?** [43-second demo](https://raw.githubusercontent.com/agnialto/project-brain/main/docs/media/project-brain-short.mp4) · [Try Brain in a disposable folder](docs/TRY_BRAIN.md) · [Report your setup experience](https://github.com/agnialto/project-brain/issues/new?template=tester-feedback.yml)

Looking for **three Claude Code users** to try one small project and report where setup gets confusing. No private repository, payment or testimonial required.

A local, per-project memory that lets any AI editor pick up where the last session stopped, using a small and
strictly capped amount of context.

Your work is split across Claude Code, Cursor, Antigravity and the Claude app, and each one starts cold. Brain keeps
one small knowledge graph per project on your machine and hands every editor the same short briefing (600 tokens
at most), a warning before it touches code that has failed before, and a place to record what it decided and what
went wrong. It makes no paid API calls and sends nothing off your machine.

- **Opt-in.** A folder without `.brain/project.toml` is invisible to Brain. Only you create a project (`brain init`).
- **Isolated.** One project per server process. No tool can read another project.
- **Capped.** Every answer the server returns has a hard token cap and says how much it left out.
- **Yours.** Everything is a markdown file you can read and edit; the graph is rebuilt from them (`brain rebuild`).

## Install

The package-registry release is not available yet. Install from this public repository with **Git** and **Python 3.11+**. The source CLI/MCP server targets Windows, macOS and Linux; this tester path is checked on Windows. Other platforms and editor integrations still need real-world testing.

```bash
git clone https://github.com/agnialto/project-brain.git
cd project-brain
python -m venv .venv
```

On **Windows PowerShell** (no activation or execution-policy change needed):

```powershell
.\.venv\Scripts\python.exe -m pip install .
.\.venv\Scripts\brain.exe --version
```

On **macOS/Linux** (use `python3` to create the environment if needed):

```bash
.venv/bin/python -m pip install .
.venv/bin/brain --version
```

Keep this installation folder in place: editor integration uses its executable path. Ollama is optional.
For the first run, follow [the disposable-folder walkthrough](docs/TRY_BRAIN.md); it includes expected results and feedback prompts.

## Desktop app

Desktop source and Windows build instructions are in [docs/APP.md](docs/APP.md). No ready-to-download desktop release is linked here yet. Use the source CLI path above for this test.

## Quickstart

```bash
cd my-project
brain init                      # shows what it will do, asks first, then scans the folder (free, local)
brain interview                 # 5 to 10 questions: goal, why you chose things, what is off-limits, what failed
brain review                    # approve, edit or reject the draft; then:  brain review --commit
brain integrate claude-code     # or: cursor | antigravity | claude-app --global
brain view                      # open the printed address to see the graph
```

`brain init` never reads `.env` or key files, respects `.gitignore` and `.brainignore`, and puts what it finds in a
staging area. Nothing is live, and no agent can write memory, until you approve the draft.

**Claude Code** asks once to trust the folder and approve the `brain` server. **Claude app**: run
`brain integrate claude-app --global`, then `brain use <project>`; it works on one project at a time.

## How a session works

1. The editor starts `brain mcp` in your project folder; Brain finds the nearest `.brain/project.toml`.
2. The agent gets the **briefing**: goal, current task and next step, your constraints, up to five failures to
   avoid, and the last handoff.
3. Before editing it calls **check_before**. A file linked to a recorded failure comes back with the failure and its fix.
4. It records decisions and failures as it goes (`record_decision`, `record_failure`, `update_task`).
5. It finishes with **end_session**. By default notes wait in a queue (`confirm` mode) until you approve them
   in `brain review` or the viewer; `brain mode auto` writes them straight away.

Eleven tools in all; none can create, delete or approve anything, list other projects, or return file contents.

## Editors

| Editor | What `brain integrate` writes | Automatic? |
| --- | --- | --- |
| Claude Code | `.mcp.json`, hooks in `.claude/settings.local.json`, `CLAUDE.md`, `AGENTS.md` | Briefing at session start and after compaction, failure warning before edits, handoff from git state at session end |
| Cursor | `.cursor/mcp.json`, an always-on rule, `AGENTS.md` (`--with-hooks` adds a session-start hook) | Rule-dependent: the model is told to call the tools |
| Antigravity | its global `~/.gemini/antigravity/mcp_config.json` (serves the active project), `AGENTS.md` | Rule-dependent |
| Any chat without tools | Copy prompt, then paste back the `BRAIN NOTES` block (Windows app, Connect editors) | Manual |
| Claude app | A snippet; with `--global` merges into the app's one config file | Model-driven |

Everything is shown as a diff and needs your yes first; running it twice changes nothing. If an editor skips the
tools, it can read `.brain/BRIEF.md`, a small file Brain keeps up to date. See `docs/CONFORMANCE.md` for what has
been tested in which editor.

## Commands

`brain --help` lists them all; `docs/CLI.md` is the full reference, generated from the code. The ones you will use most:
`init`, `review`, `status`, `brief`, `search`, `doctor`, `view`, `integrate`, `pause` / `resume`, `mode`, `refresh`,
`rebuild`, `export`, `forget`.

## Where things live

```
~/.brain/                         (override with BRAIN_HOME)
  registry.db                     which projects exist and where
  personal/                       optional lessons you chose to promote with `brain promote`
  projects/<id>/
    notes/<type>/<id>.md          the source of truth, one file per note
    graph.sqlite, vectors.sqlite  rebuilt from the markdown by `brain rebuild` (older projects keep a vectors/ folder)
    BRIEF.md, clusters.json       what the worker keeps current
    activity.log, maintenance.log what happened and when (ids and counts only, never content)
<your project>/.brain/project.toml   the marker: id and name (git-ignored by default)
```

## Privacy and security

- **Local only.** No telemetry, no update checks, no cloud. The only network connection Brain can make is to an
  Ollama on this machine (127.0.0.1 or localhost); it refuses any other host.
- **No secrets, no code, no chat.** Only short typed notes and pointers (file path, commit, line range) are stored.
  Common key, token and password patterns are redacted before anything is written, and a note that is mostly secret
  is rejected. `.env` files, key files and anything git-ignored are never read.
- **Private files.** The store is created owner-only (mode 0700, or a user-only ACL on Windows).
- **The viewer** (`brain view`) listens on `127.0.0.1` only. Every request needs the random token in the address,
  writes need it in a header too, requests with a foreign `Host` or `Origin` are refused, and the page loads
  nothing from outside.
- **Untrusted folders.** Brain looks up `git` only in your system PATH, never in the folder it is scanning.

## Optional: Ollama

If Ollama runs on this machine with `nomic-embed-text` installed, `brain maintain` switches the search index to it
and re-embeds your notes. To have it also word the cluster cards, add `llm_model = "<an installed model>"` under
`[ollama]` in the project's `meta.toml`. Without Ollama everything still works with a built-in lexical embedder, so plan-text matching in
`check_before` is weaker. Set `BRAIN_NO_OLLAMA=1` to switch every Ollama call off.

## Troubleshooting

- **`brain status` says `tracked: false`.** There is no `.brain/project.toml` here or above this folder.
- **Claude Code shows the server as "Pending approval".** Run `claude` once in the folder and approve it.
- **Claude Code refuses to edit files.** On Windows it rejects 8.3 short paths such as `C:\Users\ADMINI~1\...`;
  open the project by its long path.
- **"port in use" from `brain view`.** Use `--port 0` for any free port.
- **The server answers `tracked: false` although the project is tracked.** If you set `BRAIN_HOME`, an editor starts
  the server without your shell's environment. `brain integrate` writes it into the server entry when it is set; run it
  again after setting it.
- **Something looks off.** `brain doctor` lists stale notes, contradictions, orphans and cap problems with a
  suggested action. `brain rebuild` recreates the graph and index from the markdown.
- **An unexpected error** prints one line. Set `BRAIN_DEBUG=1` to see the full traceback.

## Status and known limits

Built in phases P1 to P7 from the PRD. Verified so far: the full automated suite on Windows with Python 3.15 and on
Ubuntu 24.04 with Python 3.12 (including the latency, memory and 50,000-file scan targets), a wheel installed into a
clean environment on both, and the seven conformance scenarios in Claude Code (`docs/CONFORMANCE.md`). **Not yet
verified:** macOS, Python 3.11 (the stated minimum; the code passes a version-compatibility scan but has not run on
it), and Cursor, Antigravity and the Claude app in practice. CI for all three operating systems is configured in
`.github/workflows/ci.yml` but has never run.
Search quality without Ollama is lexical. The graph store is SQLite; LadybugDB, which the PRD prefers, had no
wheel for the Python used in development and sits behind the same interface for later. New projects keep vectors
in SQLite through sqlite-vec because LanceDB alone pushes the server past the 150 MB idle target; projects made
before that stay on LanceDB, and `brain rebuild --vector-store lance|sqlite-vec` moves one either way.

## Development

```bash
python -m venv .venv && .venv/bin/pip install -e ".[dev]"      # Windows: .venv\Scripts\pip
pytest -m "not slow"                  # the fast suite
pytest -m slow                        # 10k-node latency, memory and scan targets (BRAIN_PERF_FACTOR=3 on slow machines)
pytest -m package                     # build the wheel and use it in a clean environment
python scripts/gen_cli_docs.py        # regenerate docs/CLI.md after changing a command
python scripts/sample_project.py DIR  # the sample project used for the per-editor conformance runs
```
