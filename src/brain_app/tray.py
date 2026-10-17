"""The tray icon: a status tooltip and a small menu. Close-to-tray and quitting are decided by main."""


def menu_model(pending: int, autostart: bool) -> list[dict]:
    """The menu as plain data, so what it says is testable without a tray."""
    waiting = f"{pending} note{'s' if pending != 1 else ''} waiting for review" if pending else "Nothing waiting for review"
    return [
        {"id": "open", "label": "Open Project Brain"},
        {"id": "status", "label": waiting, "enabled": False},
        {"id": "autostart", "label": "Start with Windows", "checked": bool(autostart)},
        {"id": "quit", "label": "Quit"},
    ]


def tooltip(pending: int) -> str:
    return f"Project Brain - {pending} waiting for review" if pending else "Project Brain"


class Tray:
    """pystray wrapper. `actions` maps menu ids to callables; `state()` returns (pending, autostart)."""

    def __init__(self, icon_image, actions: dict, state):
        import pystray

        self._pystray, self._actions, self._state = pystray, actions, state
        self._icon = pystray.Icon("ProjectBrain", icon_image, "Project Brain", menu=pystray.Menu(self._items))
        self._icon.default_action = actions.get("open")

    def _items(self):
        pending, auto = self._state()
        for item in menu_model(pending, auto):
            action = self._actions.get(item["id"], lambda *_: None)
            yield self._pystray.MenuItem(
                item["label"], lambda _icon, _item, a=action: a(), enabled=item.get("enabled", True),
                checked=(lambda _item, c=item["checked"]: c) if "checked" in item else None,
                default=item["id"] == "open")

    def refresh(self, pending: int) -> None:
        self._icon.title = tooltip(pending)
        self._icon.update_menu()

    def notify(self, message: str) -> None:
        try:
            self._icon.notify(message, "Project Brain")
        except Exception:  # nosec B110
            pass  # a toast is a courtesy

    def start(self) -> None:
        self._icon.run_detached()

    def stop(self) -> None:
        self._icon.stop()
