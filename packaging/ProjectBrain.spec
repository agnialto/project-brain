# PyInstaller spec for the desktop app: ProjectBrain.exe (windowed) and brain.exe (console) share one folder.
# Build with scripts/build_app.py, or:
#   pyinstaller packaging/ProjectBrain.spec --noconfirm --distpath build/app/dist --workpath build/app/work
import os

from PyInstaller.utils.hooks import collect_all, collect_submodules

root = os.path.abspath(os.path.join(SPECPATH, ".."))
icon = os.path.join(root, "build", "icon", "ProjectBrain.ico")
icon = icon if os.path.isfile(icon) else None

datas, binaries, hidden = [], [], []
for pkg in ("sqlite_vec", "webview"):  # native vec0 extension; the WebView2 loader and its JS
    d, b, h = collect_all(pkg)
    datas, binaries, hidden = datas + d, binaries + b, hidden + h
hidden += collect_submodules("mcp", filter=lambda name: not name.startswith("mcp.cli"), on_error="ignore")
hidden += collect_submodules("mcp_types", on_error="ignore")
hidden += ["pystray._win32", "clr_loader", "pythonnet"]
datas += [(os.path.join(root, "src", "brain", "viewer_static"), os.path.join("brain", "viewer_static"))]

# LanceDB (and pyarrow with it) is an optional extra: leaving it out saves about 100 MB
EXCLUDES = ["lancedb", "pyarrow", "pandas", "matplotlib", "tkinter", "IPython", "pytest"]
common = dict(pathex=[os.path.join(root, "src")], datas=datas, binaries=binaries, hiddenimports=hidden, excludes=EXCLUDES)

cli = Analysis([os.path.join(SPECPATH, "brain_cli.py")], **common)
app = Analysis([os.path.join(SPECPATH, "app_main.py")], **common)
MERGE((cli, "brain_cli", "brain"), (app, "app_main", "ProjectBrain"))

cli_exe = EXE(PYZ(cli.pure), cli.scripts, [], exclude_binaries=True, name="brain", console=True, icon=icon)
app_exe = EXE(PYZ(app.pure), app.scripts, [], exclude_binaries=True, name="ProjectBrain", console=False, icon=icon)
COLLECT(cli_exe, cli.binaries, cli.datas, app_exe, app.binaries, app.datas, name="Project Brain")
