"""Project Brain desktop app (Windows): a tray icon and a window over the same core as the `brain` command.

The app is a control panel. Editors still start the bundled `brain.exe` themselves over stdio, so memory keeps
working whether or not this app is open.
"""
from brain import __version__

__all__ = ["__version__"]
