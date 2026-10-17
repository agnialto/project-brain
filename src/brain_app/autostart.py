"""Start with Windows: one value in the current user's Run key. Off by default; the person switches it on."""
RUN_KEY = r"Software\Microsoft\Windows\CurrentVersion\Run"
VALUE = "ProjectBrain"


def _command(exe: str) -> str:
    return f'"{exe}" --background'  # starts hidden in the tray


def enable(exe: str, key_path: str = RUN_KEY) -> None:
    import winreg

    with winreg.CreateKeyEx(winreg.HKEY_CURRENT_USER, key_path, 0, winreg.KEY_SET_VALUE) as key:
        winreg.SetValueEx(key, VALUE, 0, winreg.REG_SZ, _command(exe))


def disable(key_path: str = RUN_KEY) -> None:
    import winreg

    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, key_path, 0, winreg.KEY_SET_VALUE) as key:
            winreg.DeleteValue(key, VALUE)
    except FileNotFoundError:
        pass  # nothing to remove


def current_command(key_path: str = RUN_KEY) -> str | None:
    try:
        import winreg

        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, key_path, 0, winreg.KEY_QUERY_VALUE) as key:
            return winreg.QueryValueEx(key, VALUE)[0]
    except (ImportError, FileNotFoundError):
        return None


def is_enabled(key_path: str = RUN_KEY) -> bool:
    return current_command(key_path) is not None
