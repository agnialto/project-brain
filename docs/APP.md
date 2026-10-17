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
| Settings | Start with Windows (off by default), data folder, version |

The window's close button hides it to the tray. The tray menu has Open, Start with Windows and Quit, and the tray
shows a notification when notes are waiting for your review. Launching the app a second time shows the first window.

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
