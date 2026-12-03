from blender_ogc3dtiles.tileset.feature_meta import TilesetMetadata, tileset_title


def test_title_from_metadata_extras_and_asset():
    assert tileset_title({"metadata": {"class": "t", "properties": {"Name": "  Notre-Dame \n de Paris "}}}) == \
        "Notre-Dame de Paris"
    assert tileset_title({"asset": {"version": "1.0", "extras": {"title": "Bayon"}}}) == "Bayon"
    assert tileset_title({"asset": {"version": "1.1", "title": "Giza"}}) == "Giza"
    assert tileset_title({"asset": {"version": "1.0"}, "root": {}}) == ""
    assert len(tileset_title({"asset": {"title": "x" * 99}})) == 40


def test_semantic_name_wins_and_urls():
    doc = {"asset": {"version": "1.1", "title": "fallback"},
           "schema": {"classes": {"ts": {"properties": {"label": {"type": "STRING", "semantic": "NAME"}}}}},
           "metadata": {"class": "ts", "properties": {"label": "Piazza San Marco"}},
           "root": {"geometricError": 1}}
    m = TilesetMetadata()
    m.note("https://h/a/tileset.json", doc, asked_url="https://h/a/tileset.json?key=1")
    assert m.title_of("https://h/a/tileset.json?key=1") == "Piazza San Marco"
    assert m.title_of("https://h/a/tileset.json?other=2") == "Piazza San Marco"
    assert m.title_of("https://h/b/tileset.json") == ""
