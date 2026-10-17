"""One copy of the app. A second launch wakes the first (shows its window) and exits.

A named mutex says "someone is already running"; a named event carries the "please show yourself" signal.
"""
import ctypes
from ctypes import wintypes

ERROR_ALREADY_EXISTS = 183
WAIT_OBJECT_0 = 0
EVENT_MODIFY_STATE = 0x0002
DEFAULT_NAME = "ProjectBrain.SingleInstance"

_HANDLES: dict[str, int] = {}
_EVENTS: dict[str, int] = {}


def _k32():
    k32 = ctypes.WinDLL("kernel32", use_last_error=True)
    k32.CreateMutexW.restype = wintypes.HANDLE
    k32.CreateMutexW.argtypes = [wintypes.LPVOID, wintypes.BOOL, wintypes.LPCWSTR]
    k32.CreateEventW.restype = wintypes.HANDLE
    k32.CreateEventW.argtypes = [wintypes.LPVOID, wintypes.BOOL, wintypes.BOOL, wintypes.LPCWSTR]
    k32.OpenEventW.restype = wintypes.HANDLE
    k32.OpenEventW.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.LPCWSTR]
    k32.SetEvent.argtypes = [wintypes.HANDLE]
    k32.WaitForSingleObject.argtypes = [wintypes.HANDLE, wintypes.DWORD]
    k32.CloseHandle.argtypes = [wintypes.HANDLE]
    return k32


def acquire(name: str = DEFAULT_NAME) -> bool:
    """True if this is the first copy. The mutex lives until release() or the process ends."""
    k32 = _k32()
    handle = k32.CreateMutexW(None, False, f"Local\\{name}")
    if ctypes.get_last_error() == ERROR_ALREADY_EXISTS:
        k32.CloseHandle(handle)
        return False
    _HANDLES[name] = handle
    _EVENTS[name] = k32.CreateEventW(None, False, False, f"Local\\{name}.wake")  # auto-reset
    return True


def wake_first(name: str = DEFAULT_NAME) -> bool:
    """Called by a second copy: ask the first to show its window. False if there is no first copy."""
    k32 = _k32()
    event = k32.OpenEventW(EVENT_MODIFY_STATE, False, f"Local\\{name}.wake")
    if not event:
        return False
    k32.SetEvent(event)
    k32.CloseHandle(event)
    return True


def wait_for_wake(name: str = DEFAULT_NAME, timeout: float = 1.0) -> bool:
    """Called by the first copy in a loop: True when a second copy asked it to show itself."""
    event = _EVENTS.get(name)
    if not event:
        return False
    return _k32().WaitForSingleObject(event, int(timeout * 1000)) == WAIT_OBJECT_0


def release(name: str = DEFAULT_NAME) -> None:
    k32 = _k32()
    for table in (_HANDLES, _EVENTS):
        handle = table.pop(name, None)
        if handle:
            k32.CloseHandle(handle)
