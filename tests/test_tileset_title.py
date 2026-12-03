from blender_ogc3dtiles.tileset.feature_meta import TilesetMetadata, tileset_title


def test_title_from_metadata_extras_and_asset():
    assert tileset_title({"metadata": {"class": "t", "properties": {"Name": "  Notre-Dame \n de Paris "}}}) == \
        "Notre-Dame de Paris"
    assert tileset_title({"asset": {"version": "1.0", "extras": {"title": "Bayon"}}}) == "Bayon"
    assert tileset_title({"asset": {"version": "1.1", "title": "Giza"}}) == "Giza"
    assert tileset_title({"asset": {"version": "1.0"}, "root": {}}) == ""
    assert len(tileset_title({"asset": {"title": "x" * 70}})) == 40
    assert tileset_title({"asset": {"title": "x" * 99}}) == ""        # over 80 characters: not a name


def test_title_follows_the_3dtiled_rule():
    # 3dtiled's aggregate builder names the tileset it writes in asset.extras.builder.name
    assert tileset_title({"asset": {"version": "1.1", "extras": {"builder": {"name": "Angkor, all temples"}}}}) ==         "Angkor, all temples"
    # generic words name nothing: the next candidate is read
    assert tileset_title({"asset": {"extras": {"name": "Tileset", "label": "Bayon"}}}) == "Bayon"
    assert tileset_title({"name": "root", "title": "untitled", "properties": {"Title": "Sacré-Coeur"}}) == "Sacré-Coeur"
    assert tileset_title({"asset": {"extras": {"name": "scene"}}, "name": "default"}) == ""
    assert tileset_title({"asset": {"extras": {"name": "x"}}}) == ""           # one character: not a name
    # the order: asset.extras, the top level, properties, the tileset metadata, asset, schema, the first layer
    doc = {"asset": {"title": "from asset", "extras": {"label": "from extras"}}, "label": "from top",
           "properties": {"name": "from properties"}, "metadata": {"properties": {"name": "from metadata"}},
           "schema": {"name": "from schema"}, "layers": [{"name": "from layer"}], "description": "from description"}
    for key, drop in (("from extras", lambda d: d["asset"].pop("extras")), ("from top", lambda d: d.pop("label")),
                      ("from properties", lambda d: d.pop("properties")), ("from metadata", lambda d: d.pop("metadata")),
                      ("from asset", lambda d: d["asset"].pop("title")), ("from schema", lambda d: d.pop("schema")),
                      ("from layer", lambda d: d.pop("layers")), ("from description", lambda d: d.pop("description"))):
        assert tileset_title(doc) == key
        drop(doc)
    assert tileset_title(doc) == ""
    assert tileset_title({"layers": [{"alias": "Bâtiments 3D"}]}) == "Bâtiments 3D"
    assert tileset_title({"asset": {"extras": {"description": "A survey of the temple, 2019"}}}) == "A survey of the temple, 2019"
    assert tileset_title({"asset": {"extras": {"name": 12}}, "name": ["a"], "layers": "x"}) == ""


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
