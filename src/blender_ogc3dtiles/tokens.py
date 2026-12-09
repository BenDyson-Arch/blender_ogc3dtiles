"""Service tokens and keys: kept in the add-on preferences, for every file.

A Cesium ion token, a Google Map Tiles API key and a Bing Maps key live in *Preferences >
Add-ons > OGC 3D Tiles > Tokens and Keys* (``PREFS``), saved with Blender's preferences, never
in a .blend. An entry or an overlay can still carry its own (*Token Override*), which wins.
Files of older versions kept the ion token in the scene (``cesium_ion_token``): it is still used
while the preference is empty, and the sidebar offers to copy it into the preferences. Nothing
here writes a token into a .blend.

A Google Photorealistic 3D Tiles URL without a key (no ``key=``, an empty one, or the library's
``YOUR_API_KEY``) gets the preference's key when the request is made (``with_google_key``): the
entry's stored URL is left as it is. ``redact`` / ``redact_url`` take keys and tokens out of
what is printed, shown or kept on tile objects. No bpy here (tests)."""
from __future__ import annotations

import re
from urllib.parse import quote, urlsplit

ION, GOOGLE, BING = "default_ion_token", "google_maps_key", "bing_maps_key"
PREFS = {"ION": ION, "GOOGLE": GOOGLE, "BING": BING}     # overlay kind -> its preference
GOOGLE_TILES_HOSTS = ("tile.googleapis.com",)
PLACEHOLDER = "YOUR_API_KEY"                              # library.API_KEY_PLACEHOLDER
SECRET_PARAMS = ("key", "access_token", "token", "api_key", "apikey")
MASK = "***"
_SECRET_RE = re.compile(r"([?&](?:" + "|".join(SECRET_PARAMS) + r")=)([^&#\s'\"]*)",
                        re.IGNORECASE)
_KEY_RE = re.compile(r"([?&]key=)([^&#]*)", re.IGNORECASE)


def pref(name: str) -> str:
    """A token or key of the preferences, "" when unset or outside Blender."""
    try:
        from .io import addon_pref
        return str(addon_pref(name, "") or "").strip()
    except Exception:                                # noqa: BLE001
        return ""


def ion_token(own: str, scene: str = "", default: str | None = None) -> str:
    """The token an ion entry is sent with: its own (Token Override), the preferences', else the
    one an older version kept in the scene."""
    default = pref(ION) if default is None else default
    return (own or "").strip() or (default or "").strip() or (scene or "").strip()


def ion_token_source(own: str, scene: str = "", default: str | None = None) -> str:
    """Where ``ion_token`` takes it from: "override", "preferences", "file" (the scene, older
    versions) or ""."""
    default = pref(ION) if default is None else default
    if (own or "").strip():
        return "override"
    if (default or "").strip():
        return "preferences"
    return "file" if (scene or "").strip() else ""


def is_google_url(url: str, hosts=None) -> bool:
    try:
        return (urlsplit((url or "").strip()).hostname or "") in (hosts or GOOGLE_TILES_HOSTS)
    except ValueError:
        return False


def url_key(url: str) -> str:
    """The URL's own ``key=``, "" when it has none, an empty one or the placeholder."""
    m = _KEY_RE.search(url or "")
    v = m.group(2).strip() if m else ""
    return "" if v == PLACEHOLDER else v


def with_google_key(url: str, key: str | None = None, hosts=None) -> str:
    """A Google Photorealistic 3D Tiles URL without a key of its own, with ``key`` (the preference's
    by default) in its ``key=``; any other URL, or one with its own key, as it is."""
    if not is_google_url(url, hosts) or url_key(url):
        return url
    key = pref(GOOGLE) if key is None else (key or "").strip()
    if not key:
        return url
    value = quote(key, safe="")
    if _KEY_RE.search(url):                          # key= empty or YOUR_API_KEY: filled in place
        return _KEY_RE.sub(lambda m: m.group(1) + value, url, count=1)
    head, sep, frag = url.partition("#")
    return head + ("&" if "?" in head else "?") + "key=" + value + sep + frag


def strip_key(url: str) -> str:
    """The URL without its ``key=`` (the preference's is added when streaming)."""
    out = re.sub(r"([?&])key=[^&#]*&?", lambda m: m.group(1), url or "", flags=re.IGNORECASE)
    return re.sub(r"[?&](#|$)", r"\1", out)


def overlay_key(kind: str, own: str) -> str:
    """An overlay's key or token: its own, else the preferences' one of its service."""
    own = (own or "").strip()
    if own or kind not in PREFS:
        return own
    return pref(PREFS[kind])


def redact_url(url: str) -> str:
    """``url`` with the values of its key / token parameters masked: kept on tile objects (saved
    in the .blend) and printed. The rest of the query stays, so two tiles keep two names."""
    return _SECRET_RE.sub(lambda m: m.group(1) + MASK, url or "")


def redact(text, secrets=()) -> str:
    """Any text (an error, a log line) with key / token parameters masked, and the preferences'
    tokens and ``secrets`` too wherever they appear."""
    out = redact_url(str(text or ""))
    for s in (*secrets, *(pref(n) for n in PREFS.values())):
        if s and len(s) >= 6:
            out = out.replace(s, MASK)
            q = quote(s, safe="")
            if q != s:
                out = out.replace(q, MASK)
    return out


def service_refusal(text: str) -> str:
    """A tileset's first request refused by Cesium ion (the token) or Google (the key), in words:
    which service and where the token is. "" for any other error (online.load_error_text says
    those). Never the address."""
    t = redact(text)
    m = re.search(r"status code (\d{3})", t)
    code = int(m.group(1)) if m else 0
    if "/v1/assets/" in t and code in (401, 403):
        return (f"Cesium ion refused the token ({code}): check it in Preferences or the "
                "Token Override")
    if code in (400, 401, 403) and ("googleapis" in t or "key=" in t):
        return f"The key was refused ({code}): check the Google key in Preferences or in the URL"
    return ""


def friendly_error(text: str) -> str:
    """A load error in words, from what cesium-native says ("Received status code 401 for asset
    response https://…"): which service refused and where to look. Redacted."""
    t = redact(text)
    m = re.search(r"status code (\d{3})", t)
    code = int(m.group(1)) if m else 0
    if "/v1/assets/" in t and code in (401, 403):
        return (f"Cesium ion refused the token ({code}): check it in Preferences or the "
                "Token Override")
    if code == 429:
        return "Too many requests (429): the service's quota is used up, try again later"
    if code in (400, 401, 403) and ("googleapis" in t or "key=" in t):
        return f"The key was refused ({code}): check the Google key in Preferences or in the URL"
    if code in (401, 403):
        return f"Access refused ({code}): {t}"
    return t
