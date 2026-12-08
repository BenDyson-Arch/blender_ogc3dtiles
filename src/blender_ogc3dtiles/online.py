"""online.py — Blender's "Allow Online Access" preference  (bpy only if it is there).

Preferences > System > Network > Allow Online Access (``bpy.app.online_access``, Blender 4.2 and later; also
``--offline-mode`` / ``--online-mode`` on the command line). While it is off the add-on reaches no server on the
internet: Start refuses the entries that need one, and place search, the library's dataset counts, the wheel
download and the other small downloads are not made. Files on disk and servers on this computer (``localhost``,
such as the 3D Tiled desktop app) still work.
"""
from __future__ import annotations

from urllib.parse import urlsplit

MESSAGE = "Allow Online Access is off in Blender (Preferences > System > Network)"
_LOCAL_HOSTS = ("localhost", "127.0.0.1", "::1", "0.0.0.0")
_ONLINE_KINDS = ("ION", "BING", "GOOGLE")        # entries and overlays that are a service on the internet


class Offline(RuntimeError):
    def __init__(self, what: str = ""):
        super().__init__(MESSAGE + (f": {what}" if what else ""))


def allowed() -> bool:
    """False only when Blender says online access is off. True outside Blender and before Blender 4.2."""
    try:
        import bpy
        return bool(getattr(bpy.app, "online_access", True))
    except Exception:                                # noqa: BLE001
        return True


def is_remote(url: str) -> bool:
    """An http(s) address that is not on this computer."""
    try:
        parts = urlsplit(str(url or "").strip())
    except ValueError:
        return False
    if parts.scheme.lower() not in ("http", "https"):
        return False
    return (parts.hostname or "").lower() not in _LOCAL_HOSTS


def check(url: str, allow=None) -> None:
    """Raise Offline when ``url`` is on the internet and online access is off."""
    if is_remote(url) and not (allowed() if allow is None else allow):
        raise Offline(urlsplit(url).hostname or "")


def needs_online(kind: str, url: str, overlays=(), server: str = "") -> bool:
    """Does a list entry reach the internet? ``overlays``: (kind, url) of the overlays it would drape;
    ``server``: the 3dtiled server of an AGGREGATE entry."""
    if kind in _ONLINE_KINDS:
        return True
    if kind == "AGGREGATE":
        if is_remote(server) or is_remote(url):
            return True
    elif is_remote(url):
        return True
    return any(k in _ONLINE_KINDS or is_remote(u) for k, u in overlays)
