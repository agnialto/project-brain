# PyInstaller spec for brain.exe on its own (the CLI and the MCP server). The desktop app's spec builds it too.
# Build:  pyinstaller packaging/brain.spec --noconfirm --distpath build/app/dist --workpath build/app/work
import os

from PyInstaller.utils.hooks import collect_all, collect_submodules

root = os.path.abspath(os.path.join(SPECPATH, ".."))

datas, binaries, hidden = [], [], []
for pkg in ("sqlite_vec",):  # carries the native vec0 extension that SQLite loads at run time
    d, b, h = collect_all(pkg)
    datas, binaries, hidden = datas + d, binaries + b, hidden + h
# the SDK imports some of its modules lazily; its own developer CLI (mcp.cli) is optional and needs typer
hidden += collect_submodules("mcp", filter=lambda name: not name.startswith("mcp.cli"), on_error="ignore")
hidden += collect_submodules("mcp_types", on_error="ignore")
datas += [(os.path.join(root, "src", "brain", "viewer_static"), os.path.join("brain", "viewer_static"))]

# LanceDB (and pyarrow with it) is an optional extra: leaving it out saves about 100 MB
EXCLUDES = ["lancedb", "pyarrow", "pandas", "matplotlib", "tkinter", "IPython", "pytest"]

a = Analysis(
    [os.path.join(SPECPATH, "brain_cli.py")],
    pathex=[os.path.join(root, "src")],
    datas=datas, binaries=binaries, hiddenimports=hidden, excludes=EXCLUDES,
)
pyz = PYZ(a.pure)
exe = EXE(pyz, a.scripts, [], exclude_binaries=True, name="brain", console=True)
coll = COLLECT(exe, a.binaries, a.datas, name="Project Brain")
