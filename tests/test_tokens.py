"""Tokens and keys in the preferences (tokens.py): which token an entry uses, the Google key filled
in at request time, and keys kept out of logs, errors and tile objects."""
import pytest

from blender_ogc3dtiles import library, tokens

KEY = "AIzaFAKEGOOGLEKEY123"
TOKEN = "eyJFAKEIONTOKEN.abc.def"


@pytest.fixture
def prefs(monkeypatch):
    values = {}
    monkeypatch.setattr(tokens, "pref", lambda name: values.get(name, ""))
    return values


# ── the ion token: override, then preferences, then the file's (older versions) ──
def test_ion_token_order(prefs):
    assert tokens.ion_token("", "") == ""
    assert tokens.ion_token("", "scene-token") == "scene-token"      # an older file, no preference
    prefs[tokens.ION] = TOKEN
    assert tokens.ion_token("", "scene-token") == TOKEN              # the preference, then the file
    assert tokens.ion_token(" own ", "scene-token") == "own"             # Token Override wins
    assert tokens.ion_token_source("", "scene-token") == "preferences"
    prefs.clear()
    assert tokens.ion_token_source("", "scene-token") == "file"
    assert tokens.ion_token_source("own", "") == "override"
    assert tokens.ion_token_source("", "") == ""


# ── Google: the key goes in the URL requested, not in the entry ──
GOOGLE = "https://tile.googleapis.com/v1/3dtiles/root.json"


def test_google_key_filled_only_when_missing(prefs):
    prefs[tokens.GOOGLE] = KEY
    assert tokens.with_google_key(GOOGLE) == GOOGLE + "?key=" + KEY
    assert tokens.with_google_key(GOOGLE + "?key=YOUR_API_KEY") == GOOGLE + "?key=" + KEY
    assert tokens.with_google_key(GOOGLE + "?key=") == GOOGLE + "?key=" + KEY
    assert tokens.with_google_key(GOOGLE + "?a=1&key=&b=2") == GOOGLE + "?a=1&key=" + KEY + "&b=2"
    assert tokens.with_google_key(GOOGLE + "?session=s1") == GOOGLE + "?session=s1&key=" + KEY
    own = GOOGLE + "?key=MYOWNKEY"
    assert tokens.with_google_key(own) == own                            # its own key wins
    other = "https://example.com/tileset.json"
    assert tokens.with_google_key(other) == other                       # never to another host
    assert tokens.with_google_key(other + "?key=") == other + "?key="


def test_google_no_key_anywhere_leaves_the_placeholder(prefs):
    url = GOOGLE + "?key=YOUR_API_KEY"
    assert tokens.with_google_key(url) == url
    assert library.placeholder_error(tokens.with_google_key(url))       # Start says what is missing
    prefs[tokens.GOOGLE] = KEY
    assert not library.placeholder_error(tokens.with_google_key(url))


def test_url_key_and_strip_key():
    assert tokens.url_key(GOOGLE + "?key=" + KEY) == KEY
    assert tokens.url_key(GOOGLE + "?key=YOUR_API_KEY") == ""
    assert tokens.url_key(GOOGLE) == ""
    assert tokens.strip_key(GOOGLE + "?key=" + KEY) == GOOGLE
    assert tokens.strip_key(GOOGLE + "?key=" + KEY + "&x=1") == GOOGLE + "?x=1"
    assert tokens.strip_key(GOOGLE + "?x=1&key=" + KEY) == GOOGLE + "?x=1"


def test_overlay_key(prefs):
    prefs[tokens.BING] = "bing-key"
    assert tokens.overlay_key("BING", "") == "bing-key"
    assert tokens.overlay_key("BING", "own") == "own"
    assert tokens.overlay_key("URL", "") == ""                           # no key for a URL template


# ── redaction: logs, errors, tile objects ──
def test_redact_url_keeps_the_rest_of_the_query():
    url = f"https://tile.googleapis.com/v1/3dtiles/datasets/CgA/files/x.glb?session=S1&key={KEY}"
    out = tokens.redact_url(url)
    assert KEY not in out and "session=S1" in out and out.endswith("key=***")
    ion = f"https://api.cesium.com/v1/assets/2275207/endpoint?access_token={TOKEN}"
    assert TOKEN not in tokens.redact_url(ion)
    assert tokens.redact_url("https://x/a.glb?v=2") == "https://x/a.glb?v=2"


def test_redact_text_and_preference_values(prefs):
    prefs[tokens.ION] = TOKEN
    msg = f"200: Received status code 403 for tileset {GOOGLE}?key={KEY}"
    assert KEY not in tokens.redact(msg)
    assert TOKEN not in tokens.redact(f"Bearer {TOKEN} refused")      # a bare token, not a URL
    assert "abc" not in tokens.redact("x abcdefgh y", secrets=("abcdefgh",))


def test_friendly_errors_name_the_service(prefs):
    ion = ("401: Received status code 401 for asset response "
           f"https://api.cesium.com/v1/assets/2275207/endpoint?access_token={TOKEN}")
    out = tokens.friendly_error(ion)
    assert out.startswith("Cesium ion refused the token (401)") and TOKEN not in out
    g = f"200: Received status code 403 for tileset {GOOGLE}?key={KEY}"
    out = tokens.friendly_error(g)
    assert "key was refused (403)" in out and KEY not in out
    quota = f"Received status code 429 for tileset {GOOGLE}?key={KEY}"
    assert "429" in tokens.friendly_error(quota)
    assert tokens.friendly_error("boom") == "boom"


# ── migration: the file's token into the preferences, then out of the file, never on its own ──
def _context(scene_token="", item_token="", url="", pref_token=""):
    from types import SimpleNamespace as NS
    it = NS(ion_token=item_token, url=url, overlays=[], active_overlay=-1)
    props = NS(cesium_ion_token=scene_token, tilesets=[it], active_tileset=0)
    addon_prefs = NS(default_ion_token=pref_token, google_maps_key="")
    prefs = NS(addons={"blender_ogc3dtiles": NS(preferences=addon_prefs)}, is_dirty=False,
               use_preferences_save=True)
    return NS(scene=NS(ogc3dtiles=props), preferences=prefs), props, it, addon_prefs


def _run(cls, context, source):
    op = cls()
    op.source = source
    op.reports = []
    op.report = lambda kind, msg: op.reports.append(msg)
    return op.execute(context), op.reports


def test_copy_scene_token_to_preferences_then_remove(monkeypatch):
    from blender_ogc3dtiles.ui import tokens_ui
    context, props, _it, addon_prefs = _context(scene_token=TOKEN)
    monkeypatch.setattr(tokens, "pref", lambda name: getattr(addon_prefs, name, ""))
    # nothing moves before a click: the file's token is used while the preference is empty
    assert tokens.ion_token("", props.cesium_ion_token) == TOKEN
    # Remove from File refuses while the preferences do not hold it: nothing is lost
    assert _run(tokens_ui.OGC3D_OT_TokenRemove, context, "SCENE_ION")[0] == {"CANCELLED"}
    assert props.cesium_ion_token == TOKEN
    assert _run(tokens_ui.OGC3D_OT_TokenToPrefs, context, "SCENE_ION")[0] == {"FINISHED"}
    assert addon_prefs.default_ion_token == TOKEN and context.preferences.is_dirty
    assert props.cesium_ion_token == TOKEN                   # Copy leaves the file as it was
    assert _run(tokens_ui.OGC3D_OT_TokenRemove, context, "SCENE_ION")[0] == {"FINISHED"}
    assert props.cesium_ion_token == ""
    assert tokens.ion_token("", props.cesium_ion_token) == TOKEN         # from the preferences now


def test_copy_refuses_to_overwrite_another_preference(monkeypatch):
    from blender_ogc3dtiles.ui import tokens_ui
    context, _props, it, addon_prefs = _context(item_token="other-token-123", pref_token=TOKEN)
    monkeypatch.setattr(tokens, "pref", lambda name: getattr(addon_prefs, name, ""))
    assert _run(tokens_ui.OGC3D_OT_TokenToPrefs, context, "ITEM_ION")[0] == {"CANCELLED"}
    assert addon_prefs.default_ion_token == TOKEN and it.ion_token == "other-token-123"


def test_google_key_out_of_the_url(monkeypatch):
    from blender_ogc3dtiles.ui import tokens_ui
    context, _props, it, addon_prefs = _context(url=f"{GOOGLE}?key={KEY}")
    monkeypatch.setattr(tokens, "pref", lambda name: getattr(addon_prefs, name, ""))
    assert _run(tokens_ui.OGC3D_OT_TokenToPrefs, context, "ITEM_GOOGLE")[0] == {"FINISHED"}
    assert addon_prefs.google_maps_key == KEY
    assert _run(tokens_ui.OGC3D_OT_TokenRemove, context, "ITEM_GOOGLE")[0] == {"FINISHED"}
    assert it.url == GOOGLE
    assert tokens.with_google_key(it.url) == f"{GOOGLE}?key={KEY}"     # added back when streaming


def test_a_refused_root_names_the_service(prefs):
    """Over upstream's message for a tileset whose first request failed: Cesium ion's token and a
    Google key are named, with where to look; anything else is upstream's text. Never the
    address."""
    from blender_ogc3dtiles import ui
    ion = ("401: Received status code 401 for asset response "
           "https://api.cesium.com/v1/assets/1/endpoint?access_token=secret-token")
    assert ui._root_error_text(ion).startswith("Cesium ion refused the token (401)")
    google = ("403: Received status code 403 for tileset "
              "https://tile.googleapis.com/v1/3dtiles/root.json?key=AIzaSECRET")
    text = ui._root_error_text(google)
    assert text.startswith("The key was refused (403)") and "AIza" not in text
    other = "404: Received status code 404 for tileset https://example.com/a/tileset.json?key=k"
    assert tokens.service_refusal(other) == ""
    assert ui._root_error_text(other) == "Did not load: HTTP 404 (not found, check the address)"
