# Project Brain for Windows (desktop app)

One download, no Python, no scripts. The app is a **control panel** over the same core as the `brain` command.
Your editors still start `brain.exe` themselves, so memory keeps working when the app window is closed.

## Install

- **Installer:** run `ProjectBrainSetup.exe`. It installs for your user only (no administrator rights) into
  `%LOCALAPPDATA%\Programs\Project Brain`, adds a Start-menu entry, and offers two unchecked options: a desktop
  shortcut and "Start with Windows". Uninstalling removes the app and leaves your memory (`%USERPROFILE%\.brain`) alone.
- **Portable:** unzip `ProjectBrain-portable.zip` anywhere and run `ProjectBrain.exe`. Editor configs point at the
  `brain.exe` beside it, so keep the folder where it is (or use Connect editors again after moving it).
- The executables are **not code-signed**, so Windows SmartScreen shows "unknown publisher" on first run
  (More info, then Run anyway). Signing needs a paid certificate.
- Needs the Microsoft Edge WebView2 runtime, which ships with Windows 11 and current Windows 10.

## What it does

| Screen | Purpose |
| --- | --- |
| Graph, Brief, Review, Doctor | The existing viewer, one project at a time |
| Projects | State, capture mode, pause/resume, export, forget (type the project name to confirm) |
| Add project | Pick a folder, free scan, interview, approve or reject each note, commit |
| Connect editors | Claude Code, Cursor, Antigravity, Claude app: see the exact change, then apply |
| Health | Editor configs that point at a program that no longer exists, with a one-click Reconnect |
| Settings | Start with Windows (off by default), data folder, version, backups |

The window's close button hides it to the tray. The tray menu has Open, Start with Windows and Quit, and the tray
shows a notification when notes are waiting for your review. Launching the app a second time shows the first window.

## More folders and backups

- **Add folder** (on a project's card in Projects, or `brain add-folder <path>` inside the project): makes another
  folder part of the same project. Editors opened in it get the same memory, and unless you skip the scan its
  components, TODOs and decision records join the graph as `scanned` notes whose paths start with the folder's name.
  A folder that belongs to another project is refused.
- **Weekly backups:** while the app is running it saves one zip a week to `%USERPROFILE%\.brainackups` (the last
  eight are kept), and you can use **Back up now** in Settings. `brain backup --if-due` does the same from a
  scheduler. Each zip holds the registry and every project's store. Restoring (Settings, or `brain restore latest`)
  brings back missing projects; replacing one that exists needs a tick or `--replace`, and the old copy is backed up
  first. Backups stay on this computer; copy the folder elsewhere yourself if you want an off-machine copy.

## Which chats and editors it works with

| Where you work | How it connects |
| --- | --- |
| Claude Code, Cursor, Antigravity | Automatic: Connect editors writes a config in the project folder; they read and record memory themselves |
| Claude desktop app | Automatic, one project at a time: Connect editors merges one entry into the app's global config; restart the app |
| A chat without tool support (a website chat, any assistant) | Manual, two clicks: "Copy prompt for chat" gives the briefing plus a note format; paste the chat's `BRAIN NOTES` block back into "Add notes from chat" |

Notes pasted from a chat go through the same checks as tool calls (secret redaction, typed notes only, paused and
onboarding projects refuse them) and wait in Review when the project is in confirm mode. A line that does not parse is
reported and skipped, never guessed.

## Why the rules still hold

- Management actions (create, forget, connect, approve) go through the window's in-process bridge, not HTTP. The
  local web API behind `brain view` is still read-and-review only; nothing an AI tool can call creates, approves
  or deletes a project (R2, R7).
- Each bridge call names one project and opens only that one (R3). Everything stays on this computer (R5).
- The app and the CLI share their code (`brain.projects`, `brain.review`, `brain.staging`, `brain.integrate`), and
  tests check that they produce the same result.

## Build it yourself

```
pip install -e ".[app,dev]"
python scripts/build_app.py          # bundle, portable zip, and the installer if Inno Setup 6 is installed
python scripts/verify_app.py         # frozen CLI flow, MCP round trip, real window, silent install and uninstall
```

`verify_app.py` uses a temporary data folder, so your own projects are not touched. `ProjectBrain.exe --selftest
--result out.json [--wizard FOLDER] [--shots DIR]` opens a real window, calls the bridge, and optionally adds a
project end to end or saves a screenshot of every screen.

## Limits

Windows only (the CLI and MCP server remain cross-platform). Unsigned. No auto-update: install the new version over
the old one (same folder, so editor configs keep working). LanceDB is not bundled; projects created before
sqlite-vec became the default show a Health message with `brain rebuild --vector-store sqlite-vec`.
