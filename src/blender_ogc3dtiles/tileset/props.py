"""
Scene-level properties for the 3D Tiles plugin.
Stored on bpy.types.Scene so they persist with the .blend file.
"""
import bpy
from bpy.props import (
    StringProperty, FloatProperty, IntProperty,
    BoolProperty, EnumProperty, CollectionProperty, FloatVectorProperty, PointerProperty,
)
from bpy.types import PropertyGroup


def _dataset_names(self, context, edit_text):
    try:
        from .. import dataset_empties
        return dataset_empties.names_matching(edit_text)
    except Exception:          # noqa: BLE001
        return []


def _on_origin_dataset(self, context):
    try:
        from ..ui import origin_to_dataset
        origin_to_dataset(context, self)
    except Exception as e:     # noqa: BLE001
        print(f"[3DTiles] origin at dataset: {e}")


def _on_item_url(self, context):
    """A typed or pasted path on a mapped network drive (Z:) becomes its share path, as a browsed one does
    (preference 'Mapped drives as UNC'). Comes back here once with the share path, which is left alone."""
    try:
        from .. import paths
        from ..io import addon_pref
        u = self.url.strip().strip('"')
        if paths.is_local_path(u) and addon_pref("mapped_drives_as_unc", True):
            unc = paths.mapped_drive_unc(u)
            if unc and unc != self.url:
                self.url = unc
    except Exception:          # noqa: BLE001
        pass


def _on_item_sse(self, context):
    """Push a live SSE edit to the running stream (both backends)."""
    try:
        from ..ui import apply_item_sse
        apply_item_sse(self)
    except Exception:          # noqa: BLE001 — UI not registered (tests)
        pass


def _on_global_sse(self, context):
    try:
        from ..ui import apply_global_sse
        apply_global_sse(self)
    except Exception:          # noqa: BLE001
        pass


# ── per-machine settings: in the add-on preferences, read and written through the scene ──
# Concurrent Requests, the caches and the build budgets depend on the computer, not on the scene:
# they live in the add-on preferences (addon_prefs, "Performance" and "Cache"). The scene keeps a
# property of the same name whose get / set go to the preferences, so every ``props.<name>`` keeps
# working; a value an older .blend stored stays in it, unused. Outside Blender (tests) the get
# returns the default.
PREF_BACKED = ("max_concurrent_requests", "native_cache_mb", "use_disk_cache", "imports_per_tick",
               "nav_build_ms", "gather_ms", "idle_batches", "max_elements_m", "tile_shaders",
               "max_loaded_tiles")


def _prefs():
    try:
        from ..addon_prefs import _get_prefs
        return _get_prefs(bpy.context)
    except Exception:          # noqa: BLE001 — preferences not registered (tests)
        return None


def _pref_backed(name: str, default, items=None):
    """get / set of a scene property whose value lives in the add-on preferences. ``items``: an
    EnumProperty's identifiers, whose get / set take an index."""
    def get(self):
        prefs = _prefs()
        value = getattr(prefs, name, default) if prefs is not None else default
        return items.index(value) if items is not None and value in items else value

    def put(self, value):
        prefs = _prefs()
        if prefs is not None:
            setattr(prefs, name, items[value] if items is not None else value)
    return {"get": get, "set": put}


TILE_SHADERS = [
    ("ALWAYS", "Instant switches", "In every tile when it loads, doing nothing until a box is ticked. "
                                   "Ticking a box is immediate; tiles cost a little more to draw"),
    ("ON_USE", "Lighter tiles", "Only when a box is ticked. Tiles draw at their fastest; ticking or "
                                "unticking a box on many loaded tiles freezes the viewport for a "
                                "few seconds"),
]


def _on_concurrent_requests(self, context):
    try:
        from ..ui import _state
        for st in _state["streams"].values():
            b = st.get("backend")
            if b is not None and hasattr(b, "set_max_loads"):
                b.set_max_loads(self.max_concurrent_requests)
    except Exception:          # noqa: BLE001
        pass


def _on_tile_bounds(self, context):
    try:
        from .. import tile_bounds
        tile_bounds.enable(self.tile_bounds != "OFF")
    except Exception:          # noqa: BLE001
        pass


def _on_tile_bounds_look(self, context):
    try:
        from .. import tile_bounds
        tile_bounds.invalidate()
    except Exception:          # noqa: BLE001
        pass


def _on_dataset_marker_size(self, context):
    try:
        from .. import dataset_empties
        dataset_empties.resize(context.scene)
    except Exception as e:                        # noqa: BLE001
        print(f"[3DTiles] dataset markers: {e}")


def _on_meta_color(self, context):
    try:
        from .. import materials
        materials.set_metadata_colors(context.scene)
    except Exception as e:                        # noqa: BLE001
        print(f"[3DTiles] metadata colors: {e}")


def _on_phase_year(self, context):
    try:
        from .. import phases
        phases.apply_year(context.scene)
    except Exception as e:                        # noqa: BLE001
        print(f"[3DTiles] phases: {e}")


def _on_voxel_project(self, context):
    try:
        from .. import voxel_lookup
        voxel_lookup.sync_materials(context.scene)
        voxel_lookup.update_settings(context.scene)
    except Exception as e:                        # noqa: BLE001
        print(f"[3DTiles] voxel colors: {e}")


def _on_voxel_opacity(self, context):
    try:
        from .. import materials
        materials.update_voxel_volume_material(context.scene)
    except Exception as e:                        # noqa: BLE001
        print(f"[3DTiles] voxel opacity: {e}")


def _on_meta_source(self, context):
    self["meta_range_custom"] = False
    self["meta_color"] = True                 # picking what to color by switches the coloring on
    try:
        from .. import materials
        if self.meta_source == "ELEVATION":
            materials.elevation_range(context.scene, rescan=True)
        if self.meta_color:
            materials.set_metadata_colors(context.scene)
        else:
            materials.update_metadata_group(context.scene)
    except Exception as e:                        # noqa: BLE001
        print(f"[3DTiles] color by: {e}")


def _on_meta_column(self, context):
    self["meta_range_custom"] = False
    try:
        from .. import materials, voxel_lookup
        from ..io import refresh_feature_attributes
        refresh_feature_attributes(context.scene)
        materials.update_metadata_group(context.scene)
        voxel_lookup.rebuild(context.scene)
    except Exception as e:                        # noqa: BLE001
        print(f"[3DTiles] metadata column: {e}")


def _on_meta_range(self, context):
    from .. import materials
    materials.update_metadata_group(context.scene)


def _on_meta_range_custom(self, context):
    from .. import materials
    from ..tileset.feature_meta import REGISTRY
    col = REGISTRY.get(self.meta_column)
    if self.meta_range_custom and self.meta_source == "ELEVATION":
        self["meta_range_min"], self["meta_range_max"] = materials.elevation_range(context.scene)
    elif self.meta_range_custom and self.meta_source == "OBJECT":
        self["meta_range_min"], self["meta_range_max"] = materials.tile_value_range(context.scene)
    elif self.meta_range_custom and col is not None and col.hi >= col.lo:
        self["meta_range_min"], self["meta_range_max"] = col.lo, col.hi     # no update per value
    materials.update_metadata_group(context.scene)


def _on_meta_strength(self, context):
    try:
        from .. import materials
        materials.update_metadata_group(context.scene)
    except Exception as e:                        # noqa: BLE001
        print(f"[3DTiles] metadata strength: {e}")


def _on_meta_class_color(self, context):
    try:
        from .. import materials
        materials.write_palette(context.scene)
    except Exception as e:                        # noqa: BLE001
        print(f"[3DTiles] metadata palette: {e}")


def _on_clip_materials(self, context):
    try:
        from .. import materials
        materials.set_clip_materials(bool(self.clip_materials))
    except Exception as e:                        # noqa: BLE001
        print(f"[3DTiles] clip materials: {e}")


def _on_backface_mode(self, context):
    try:
        from .. import materials
        materials.set_backface_mode(self.backface_mode)
    except Exception as e:                        # noqa: BLE001
        print(f"[3DTiles] backface mode: {e}")


def _on_backface_color(self, context):
    try:
        from .. import materials
        materials.write_backface_color(self)
    except Exception as e:                        # noqa: BLE001
        print(f"[3DTiles] back-face colour: {e}")


def _on_tile_geometry(self, context):
    try:
        from .. import io
        io.set_tile_geometry(bool(self.tile_geometry))
    except Exception as e:                        # noqa: BLE001
        print(f"[3DTiles] tile geometry nodes: {e}")


def _on_point_radius(self, context):
    from ..io import apply_point_radius
    apply_point_radius(context.scene)


def _on_relight_gold(self, context):
    from .. import materials
    materials.set_gold_enabled(self.relight_gold)


def _on_shadeless(self, context):
    from .. import materials
    materials.apply_shadeless(context.scene)


def _on_xray(self, context):
    from .. import xray
    xray.apply(context.scene)


def _on_xray_params(self, context):
    from .. import xray
    xray.update_params(self)


def _on_point_display(self, context):
    from ..io import apply_point_display
    apply_point_display(self.point_display)


def _on_point_scale(self, context):
    from ..io import apply_point_scale
    apply_point_scale(self.point_scale)


def _on_relight(self, context):
    try:
        from .. import materials
        materials.set_relight(bool(self.auto_relight))
        if self.auto_relight:                     # the shared nodes are for the lit look: leave Shadeless and X-ray
            if self.xray:
                self.xray = False
            if self.shadeless:
                self.shadeless = False
    except Exception as e:                        # noqa: BLE001
        print(f"[3DTiles] relight: {e}")


def _on_comp_enabled(self, context):
    try:
        from .. import compositor
        compositor.set_enabled(context, bool(self.comp_enabled))
    except Exception as e:                        # noqa: BLE001
        print(f"[3DTiles] compositor: {e}")


def _on_comp_stable(self, context):
    try:
        from .. import compositor
        compositor.set_stable_viewport(context.scene, self.comp_stable_viewport
                                       and compositor.is_built(context.scene))
    except Exception:          # noqa: BLE001
        pass


def _on_comp(self, context):
    """Compositor sliders drive Value nodes of the existing tree (no rebuild)."""
    try:
        from .. import compositor
        compositor.apply_settings(context.scene)
    except Exception:          # noqa: BLE001
        pass


def _on_overlay_alpha(self, context):
    from ..overlays import set_overlay_alpha
    set_overlay_alpha(self.uid, effective_alpha(self))


def effective_alpha(ov) -> float:
    """An overlay's Opacity times its entry's overlay Opacity: what its tile materials show."""
    path = ov.path_from_id()                         # tilesets[i].overlays[j]
    try:
        item = ov.id_data.path_resolve(path.rsplit(".overlays[", 1)[0])
        return float(ov.alpha) * float(item.overlay_opacity)
    except (ValueError, AttributeError, ReferenceError):
        return float(ov.alpha)


def _on_overlay_edit(self, context):
    """Type / URL / key / layer / levels edited: re-create the overlay on a
    running tileset (cesium-native drops its rasters and loads the new ones)."""
    from ..ui import overlay_live_refresh
    from .native_backend import decode_braces
    url = decode_braces(self.url)
    if url != self.url:
        self.url = url      # shows the braces, and comes back here once
        return
    overlay_live_refresh(context.scene, self)


def _on_item_overlay_opacity(self, context):
    """The entry's overlay Opacity: multiplies each overlay's own, live."""
    from ..overlays import set_overlay_alpha
    for ov in self.overlays:
        if ov.uid:
            set_overlay_alpha(ov.uid, ov.alpha * self.overlay_opacity)


def _on_item_overlay_detail(self, context):
    """The tileset's Raster detail px: re-create its overlays that follow it."""
    from ..ui import overlay_live_refresh
    for ov in self.overlays:
        overlay_live_refresh(context.scene, ov)


def _on_scatter(self, context):
    from .. import scatter
    scatter.refresh(context.scene)


def _on_water(self, context):
    from .. import water
    water.refresh(context.scene)


def _on_scatter_toggle(self, context):
    """Scatter ticked: an overlay starts with one class (trees on Esri's land cover)."""
    if self.scatter and not len(self.scatter_classes):
        self.scatter_classes.add()
    _on_scatter(self, context)


def _on_overlay_enabled(self, context):
    """Ticking an overlay while its tileset streams adds it to the running
    cesium-native tileset (loaded tiles are reloaded with the new texture
    coordinates); unticking removes it."""
    from ..ui import overlay_live_toggle
    overlay_live_toggle(context.scene, self)


OVERLAY_KINDS = [
    ("URL", "URL template", "XYZ template with {z}/{x}/{y} (web mercator, y from the north: OSM, "
     "Esri, MapTiler...); write {-y} for TMS-ordered servers, {q} for a Bing quadkey, {0-3} "
     "for rotating subdomains"),
    ("TMS", "TMS", "Tile Map Service root (tilemapresource.xml)"),
    ("WMTS", "WMTS", "OGC Web Map Tile Service (KVP or REST url, layer, style, tile matrix set)"),
    ("WMS", "WMS", "OGC Web Map Service (layers, format)"),
    ("ION", "Cesium ion", "ion imagery asset id + token"),
    ("BING", "Bing Maps", "Bing Maps imagery (key, style)"),
    ("GOOGLE", "Google Map Tiles", "Google Map Tiles API 2D imagery (API key)"),
    ("DEBUG", "Debug colours", "cesium-native's tile colouriser (no server)"),
    ("GEOJSON", "GeoJSON", "A GeoJSON file or URL drawn into imagery by cesium-native: polygons filled, lines "
     "and polygon outlines stroked (white and 4 m unless set otherwise), transparent elsewhere. A mask: OpenStreetMap water for a water shader, building footprints, a "
     "scatter class. Read once when the overlay starts"),
]


def _on_place_query(self, context):
    from ..ui import _on_place_query as cb
    cb(self, context)


def _on_origin_edit(self, context):
    from .origin import on_origin_edit
    on_origin_edit(self, context)


def _on_use_scene_georef(self, context):
    from .. import scene_georef
    scene_georef.on_toggle(self.id_data)


def _on_origin_text(self, context):
    from .origin import OriginTextError, read_origin_text, read_projected_text
    if not self.origin_text:
        self.origin_text_status = ""
        return
    proj, crs = entry_projection(self)
    try:
        if proj is not None:
            from .. import scene_georef
            from .georef import GeorefError
            e, n, h = read_projected_text(self.origin_text)
            try:
                lat, lon = scene_georef.from_crs(proj, e, n)
            except GeorefError as err:
                raise OriginTextError(str(err)) from err
            lla = (lat, lon, h)
        else:
            lla = read_origin_text(self.origin_text)
    except OriginTextError as err:
        self.origin_text_status = f"Not set: {err}"
        return
    from ..origin_change import enter_origin
    self.origin_text_status = enter_origin(self, lla)


# ── Location: one choice over origin_mode and use_scene_georef, and the CRS it is shown / entered
# in ──────────
LOCATION_CHOICES = [
    ("GEOREF", "Use Scene Georeference",
     "The scene's georeference (its SRID, crs x and crs y, or the anchor point of the scene's "
     "project): the origin follows it, and with a CRS each tileset is fitted to its map "
     "projection. Nothing is written to it while it is followed", 0),
    ("AUTO", "Centre on First Tileset",
     "Centre on the first tileset; later starts keep the origin when the new tileset is within "
     "'Reuse within' of it", 1),
    ("SEARCH", "Search for a Place",
     "Find a place by name (Photon, OpenStreetMap) and put the origin on the ground there; until "
     "one is picked, centres on the first tileset", 2),
    ("CUSTOM", "Enter Coordinates",
     "Type or paste the origin: latitude, longitude[, height], or easting, northing in a "
     "projected CRS", 3),
    # 4 was "Keep Current Origin" (gone: Enter Coordinates does the same, its fields hold it)
    ("DATASET", "Origin at a Dataset",
     "The centre of a dataset of a tileset of tilesets, picked by the name of its Empty; until "
     "one is picked, centres on the first tileset", 5),
]
_CHOICE_ID = {v: k for k, _n, _d, v in LOCATION_CHOICES}
_MODE_VALUE = {k: v for k, _n, _d, v in LOCATION_CHOICES if k != "GEOREF"}


def georef_found(props) -> bool:
    from .. import scene_georef
    return scene_georef.detect(props.id_data) is not None


def _get_location_choice(self):
    if self.use_scene_georef and georef_found(self):
        return 0
    return _MODE_VALUE.get(self.origin_mode, 1)


def _set_location_choice(self, value):
    ident = _CHOICE_ID.get(value, "AUTO")
    found = georef_found(self)
    if ident == "GEOREF":
        if found and not self.use_scene_georef:
            self.use_scene_georef = True
        return
    if found and self.use_scene_georef:
        self.use_scene_georef = False
    self.origin_mode = ident


CRS_CHOICES = [
    ("SCENE", "Scene CRS", "The scene's projected CRS (its SRID, or the CRS of the scene's "
     "project); latitude / longitude when it has none"),
    ("LATLON", "Latitude / Longitude", "WGS84 degrees"),
    ("EPSG", "Other CRS", "A projected CRS typed as an EPSG code"),
]


def _crs_of(props, which: str) -> str:
    from .. import scene_georef
    if which == "SCENE":
        return scene_georef.scene_crs(props.id_data)
    if which == "EPSG":
        return props.origin_epsg.strip()
    return ""


def entry_projection(props):
    """(Projection or None, CRS text) of Coordinates In: None means latitude / longitude."""
    from .. import scene_georef
    crs = _crs_of(props, props.origin_entry_in)
    proj, _why = scene_georef.crs_projection(crs) if crs else (None, "")
    return proj, crs


class ScatterClassItem(PropertyGroup):
    """One class of a scatter mask: a colour of the overlay, and what grows there."""
    name: StringProperty(name="Name", default="Trees", update=_on_scatter)
    enabled: BoolProperty(name="Use", default=True, update=_on_scatter)
    color: FloatVectorProperty(
        name="Colour", subtype="COLOR_GAMMA", size=3, min=0.0, max=1.0,
        default=(53 / 255, 130 / 255, 33 / 255),
        description="The mask colour of this class. Pick it with the eyedropper over the overlay in the "
                    "viewport (with the overlay's Opacity above 0). Default: the trees class of Esri's 10 m "
                    "land cover", update=_on_scatter)
    tolerance: FloatProperty(
        name="Tolerance", description="How far from the colour a pixel may be (distance in RGB, 0 to 1.7)",
        default=0.12, min=0.0, max=1.8, update=_on_scatter)
    density: FloatProperty(
        name="Density", description="Objects per square metre (0.004: one per 250 m²)",
        default=0.004, min=0.0, soft_max=0.1, precision=4, update=_on_scatter)
    max_per_tile: IntProperty(
        name="Max per tile", description="At most this many objects of this class on one tile, whatever its "
                                         "area: far, coarse tiles get no more than near ones",
        default=6000, min=0, soft_max=50000, update=_on_scatter)
    size: FloatProperty(
        name="Size", description="Scale of the objects (each varies from 0.6 to 1.4 times this)",
        default=1.0, min=0.01, soft_max=10.0, update=_on_scatter)
    object: PointerProperty(
        name="Object", type=bpy.types.Object,
        description="Object to scatter (its collection's instancing is not used: one object). Empty: a cone "
                    "12 m tall in a darker shade of the class colour", update=_on_scatter)
    align: EnumProperty(
        name="Stand", items=(("UP", "Up", "Objects stand along the scene's +Z, whatever the slope"),
                             ("NORMAL", "Along Normal", "Objects stand perpendicular to the surface under them")),
        default="UP", update=_on_scatter)


class OverlayItem(PropertyGroup):
    """A raster overlay draped on one tileset (cesium-native backend)."""
    name: StringProperty(name="Name", default="overlay")
    kind: EnumProperty(name="Type", items=OVERLAY_KINDS, default="URL", update=_on_overlay_edit)
    url: StringProperty(name="URL", description="Service URL / template / TMS root / WMTS "
                        "or WMS endpoint; ion asset id for Cesium ion", default="", update=_on_overlay_edit)
    key: StringProperty(name="Token Override",
                        description="This overlay's own API key or access token, saved in the "
                                    ".blend. Empty: the one of Preferences > Tokens and Keys",
                        subtype='PASSWORD', default="", update=_on_overlay_edit)
    show_token: BoolProperty(name="Show", description="Unfold the Token Override", default=False)
    layer: StringProperty(name="Layer", description="WMTS layer / WMS layers / Bing style "
                          "(Aerial, AerialWithLabels, Road) / Google map type (satellite, roadmap)",
                          default="", update=_on_overlay_edit)
    style: StringProperty(name="Style", description="WMTS style (default 'default')", default="default", update=_on_overlay_edit)
    matrix_set: StringProperty(name="Matrix set", description="WMTS tile matrix set id "
                               "(e.g. GoogleMapsCompatible, EPSG:3857)", default="", update=_on_overlay_edit)
    image_format: StringProperty(name="Format", description="WMTS / WMS image MIME type",
                                 default="image/png", update=_on_overlay_edit)
    min_level: IntProperty(name="Min level", default=0, min=0, max=30, update=_on_overlay_edit)
    max_level: IntProperty(name="Max level", default=19, min=0, max=30, update=_on_overlay_edit)
    scatter: BoolProperty(
        name="Scatter", description="Use this overlay as a mask: scatter objects on the tiles where it shows "
                                    "the colours of the classes below (trees on the forest of a land-cover map). "
                                    "Tiles streamed later are scattered too. Opacity 0 keeps the mask hidden, "
                                    "under an aerial image of another overlay for instance. Live",
        default=False, update=_on_scatter_toggle)
    water: BoolProperty(
        name="Water", description="Where this overlay's alpha is 1 (OpenStreetMap water polygons as a GeoJSON "
                                  "overlay, for instance), the tiles get a water surface: the shared group "
                                  "'OGC3D Water' mixed in at the material output. Works with Opacity 0. Live",
        default=False, update=_on_water)
    scatter_classes: CollectionProperty(type=ScatterClassItem)
    active_scatter_class: IntProperty(default=0)
    enabled: BoolProperty(name="Use", description="Drape this overlay (live: loaded tiles are "
                          "reloaded with the overlay)", default=True, update=_on_overlay_enabled)
    alpha: FloatProperty(name="Opacity", description="Blend over the tile textures (live)",
                         default=1.0, min=0.0, max=1.0, update=_on_overlay_alpha)
    # GeoJSON: how cesium-native draws the features into imagery (its VectorStyle). Restarts the overlay
    geojson_color: FloatVectorProperty(
        name="Fill colour", description="GeoJSON: colour and opacity the polygons are filled with. The opacity "
                                        "lets what is below show through, as the overlay's Opacity does",
        subtype="COLOR_GAMMA", size=4,
        min=0.0, max=1.0, default=(1.0, 1.0, 1.0, 1.0), update=_on_overlay_edit)
    geojson_stroke: FloatVectorProperty(
        name="Stroke colour", description="GeoJSON: colour and opacity of the lines, and of the outlines of "
                                          "the polygons",
        subtype="COLOR_GAMMA", size=4,
        min=0.0, max=1.0, default=(1.0, 1.0, 1.0, 1.0), update=_on_overlay_edit)
    line_width: FloatProperty(
        name="Line width", description="GeoJSON: width of the lines and of the polygon outlines on the "
                                       "ground, in metres (type 20 km for a country seen from space). 0 draws "
                                       "no line and no outline",
        subtype="DISTANCE", unit="LENGTH", default=4.0, min=0.0, soft_max=100000.0, update=_on_overlay_edit)
    uid: StringProperty(default="", options={'HIDDEN'})


TILESET_KINDS = [
    ("TILESET", "3D Tiles", "tileset.json URL or local path", "MOD_ARRAY", 0),
    ("ION", "Cesium ion", "Cesium ion asset (asset id + access token; needs the cesium-native backend)",
     "URL", 1),
    ("GLOBE", "WGS84 globe", "cesium-native's procedural ellipsoid: a bare globe to drape raster "
     "overlays on (needs the cesium-native backend)", "WORLD", 2),
    ("TERRAIN", "Quantized-mesh terrain", "layer.json URL of a quantized-mesh server, streamed like a "
     "tileset (needs the cesium-native backend). For Cesium World Terrain, use a Cesium ion entry",
     "RNDCURVE", 3),
    ("AGGREGATE", "3dtiled aggregate", "Many datasets as one tileset of tilesets, built by a 3dtiled server: "
     "the name of a set the server knows, or a manifest file (a list of datasets) that is sent to it on Start",
     "GEOMETRY_NODES", 4),
    ("PLANE", "Image Plane", "A surface that only carries its raster overlays: a georeferenced map or an "
     "orthophoto, see-through where they have no imagery, flat on the scene's ground or on the ellipsoid "
     "(needs the cesium-native backend)", "IMAGE_REFERENCE", 5),
]
PLANE_SHAPES = [
    ("FLAT", "Flat", "On the plane tangent to the Earth at the scene origin: the plane lies on Blender's ground, "
     "raised by the Height below"),
    ("CURVED", "Ellipsoid", "Follows the WGS84 ellipsoid, raised to the origin's height so that it meets the flat "
     "plane at the scene origin, then by the Height below"),
]


def _on_plane_height(self, context):
    from ..ui.plane import height_live
    height_live(self)


def _on_relation_lines(self, context):
    from ..ui import _set_relationship_lines
    _set_relationship_lines(context, not self.hide_relation_lines)


def _unfold(self, use: str, show: str) -> None:
    """Ticking a box opens it: its settings are what comes next."""
    if getattr(self, use) and not getattr(self, show):
        setattr(self, show, True)


def _on_clip_edit(self, context):
    """Clipping list / mode edited: rebuild the masks of a running tileset."""
    from ..ui import clip_mark_dirty
    clip_mark_dirty(context.scene, self)


def _first_row_later(item, use: str, coll: str) -> None:
    """Ticking a box whose list is empty adds a first row, ready to fill (an overlay to type the URL of, a clip
    volume to pick the object of). Looked at once the current operation is over: a library entry or a pasted
    setup ticks the box before it fills the list, and gets no extra row."""
    if not getattr(item, use) or len(getattr(item, coll)):
        return
    scene, path = item.id_data, item.path_from_id()

    def later():
        try:
            it = scene.path_resolve(path)
        except (ReferenceError, ValueError):
            return None
        if getattr(it, use) and not len(getattr(it, coll)):
            from ..ui import add_first_row
            add_first_row(it, coll)
        return None
    bpy.app.timers.register(later, first_interval=0.0)


def _on_use_clipping(self, context):
    _unfold(self, "use_clipping", "show_clipping")
    _first_row_later(self, "use_clipping", "clip_polygons")
    _on_clip_edit(self, context)


def _on_blend(self, context):
    from ..blend import on_change
    on_change(self, context)


def _on_use_blend(self, context):
    _unfold(self, "use_blend", "show_blend")
    _on_blend(self, context)


def _on_color(self, context):
    from ..color_correct import on_change
    on_change(self, context)


def _on_use_color(self, context):
    _unfold(self, "use_color", "show_color")
    _on_color(self, context)
    if self.use_color:
        try:
            from ..color_correct import apply_all
            apply_all(self)
        except Exception as e:                       # noqa: BLE001
            print(f"[3DTiles] color correction: {e}")


def tileset_of(obj):
    """(uid of the streaming tileset this object belongs to, its root Empty): a tile, a dataset Empty or the
    root itself. (None, None) for anything else."""
    try:
        from ..ui import _state
        roots = {st.get("root_obj"): uid for uid, st in _state["streams"].items() if st.get("root_obj")}
    except Exception:                                # noqa: BLE001
        return None, None
    while obj is not None:
        if obj.name in roots:
            return roots[obj.name], obj
        obj = obj.parent
    return None, None


_ref_items: list = []                    # Blender keeps no reference to the strings of a dynamic enum


def _others(self):
    props = getattr(self.id_data, "ogc3dtiles", None)
    return [it for it in props.tilesets if it != self and it.name] if props is not None else []


def _color_ref_items(self, context):
    _ref_items[:] = [("NONE", "None", "No reference tileset")] + [
        (f"T{i}", it.name, f"Match this tileset's colors to {it.name}") for i, it in enumerate(_others(self))]
    return _ref_items


def _color_ref_get(self):
    return next((i + 1 for i, it in enumerate(_others(self)) if it.name == self.color_ref), 0)


def _color_ref_set(self, value):
    others = _others(self)
    self.color_ref = others[value - 1].name if 0 < value <= len(others) else ""


def _camera_poll(self, obj):
    return obj.type == "CAMERA"


def _clip_object_poll(self, obj):
    return obj.type in {"MESH", "CURVE"} and "tile_url" not in obj


CLIP_SHAPES = [
    ("CLIP_POLYGON", "Clip-polygon", "Each closed outline of the object, seen from above, extruded "
     "along the tileset's Z without limit (like Cesium's clipping polygons)"),
    ("BOX", "Box", "The object's bounding box with its location, rotation and scale: "
     "clips in 3D, so it can cut the top of a building only"),
]


class ClipPolygonItem(PropertyGroup):
    """A Blender object that clips a tileset: its outline seen from above
    (clip-polygon) or its bounding box (box)."""
    obj: bpy.props.PointerProperty(
        name="Object", type=bpy.types.Object, poll=_clip_object_poll,
        description="Mesh or curve. Clip-polygon: each closed outline (boundary edges, or the edges "
                    "of a face-less mesh / curve), seen from above, is one polygon. Box: the "
                    "object's bounding box. Moving or editing it updates the cut",
        update=_on_clip_edit)
    enabled: BoolProperty(name="Use", default=True, update=_on_clip_edit)
    shape: EnumProperty(name="Shape", items=CLIP_SHAPES, default="CLIP_POLYGON", update=_on_clip_edit)


# value: (combine op over the volumes, term per volume)
CLIP_MODES = [
    ("CUT_ANY", "Cut inside any", "Remove what is inside at least one volume (their union)"),
    ("CUT_ALL", "Cut inside all", "Remove only what is inside every volume (their overlap)"),
    ("KEEP_ANY", "Keep inside any", "Keep what is inside at least one volume: removes what "
     "is outside all of them"),
    ("KEEP_ALL", "Keep inside all", "Keep only the overlap of the volumes: removes what is "
     "outside any of them"),
]


def _on_item_kind(self, context):
    # bare ground is only useful with imagery on it, and an Image Plane is nothing else
    if self.kind in ("GLOBE", "TERRAIN", "PLANE"):
        self.use_overlays = True
    if self.kind == "PLANE" and (not self.name or self.name.startswith("tileset")):
        self.name = "Image Plane"


def _on_item_use_overlays(self, context):
    _unfold(self, "use_overlays", "show_overlays")
    _first_row_later(self, "use_overlays", "overlays")
    from ..ui import overlays_live_toggle
    overlays_live_toggle(context.scene, self)


class MetaColumnItem(PropertyGroup):
    kind: StringProperty()         # "number" or "class"
    # range of a number column, kept in the file so a reopened .blend still
    # knows it (the registry the workers fill lives in memory only)
    lo: FloatProperty()
    hi: FloatProperty(default=-1.0)   # hi < lo: no range stored


class MetaClassItem(PropertyGroup):
    column: StringProperty()
    code: IntProperty()
    color: FloatVectorProperty(
        name="Color", subtype="COLOR", size=3, min=0.0, max=1.0,
        update=_on_meta_class_color,
    )
    alpha: FloatProperty(
        name="Opacity", description="Opacity of this class: 0 hides it (the ground of a LiDAR "
                                    "cloud, for one)",
        subtype="FACTOR", default=1.0, min=0.0, max=1.0, update=_on_meta_class_color,
    )
    shown: BoolProperty(
        name="Show", description="Show the faces and points of this class. Hidden classes are cut out of the "
                                 "tiles; with Strength at 0 the shown ones keep the tile's own colors",
        default=True, update=_on_meta_class_color,
    )


class TilesetItem(PropertyGroup):
    """One streamed tileset (list entry in the sidebar)."""
    name: StringProperty(name="Name", default="tileset")
    notes: StringProperty(name="Notes", default="",
                          description="What the library says of this entry: its content, licence and credit. "
                                      "Shown as the tooltip of the info button beside Type")
    kind: EnumProperty(name="Type", items=TILESET_KINDS, default="TILESET", update=_on_item_kind)
    url: StringProperty(name="Tileset URL", description="tileset.json URL or local path", default="",
                        update=_on_item_url)
    ion_asset_id: IntProperty(name="Asset id", description="Cesium ion asset id", default=0, min=0)
    ion_token: StringProperty(name="Token Override",
                              description="This entry's own Cesium ion token, saved in the "
                                          ".blend (only sent to Cesium ion). Empty: the one of "
                                          "Preferences > Tokens and Keys",
                              subtype='PASSWORD', default="")
    show_token: BoolProperty(
        name="Show", default=False,
        description="Unfold the Overrides: this tileset's own Max SSE and token")
    use_overlays: BoolProperty(
        name="Raster overlays",
        description="Drape raster imagery on this entry (cesium-native backend). Live",
        default=False, update=_on_item_use_overlays)
    enabled: BoolProperty(
        name="Stream",
        description="Stream this tileset. Unticked = paused: nothing is loaded or evicted "
                    "(use the eye to hide the loaded tiles)",
        default=True)
    use_own_sse: BoolProperty(
        name="Override Max SSE", description="Stream this tileset with its own Max SSE instead of the "
                                             "scene's (Max SSE (live), in LOD / Streaming)",
        default=False, update=_on_item_sse)
    max_sse: FloatProperty(name="Max SSE", description="Screen-space error threshold (px) for "
                           "this tileset when 'Override Max SSE' is ticked; lower = finer tiles. Live",
                           default=16.0, min=1.0, max=512.0, update=_on_item_sse)
    uid: StringProperty(default="", options={'HIDDEN'})
    # dataset_empties: {external tileset URL: the 16 numbers of its Empty's own matrix}, as JSON
    dataset_offsets: StringProperty(default="", options={'HIDDEN'})
    dataset_empties: BoolProperty(
        name="Markers - datasets locations",
        description="In a tileset that only gathers other tilesets (an aggregate of datasets), give each "
                    "dataset an Empty under the tileset's root and parent its tiles to it. The Empty sits at "
                    "the dataset's centre with Z up: its Location Z is a height offset, kept with the scene. "
                    "Tiles are still selected where the dataset says it is. cesium-native backend; applies "
                    "to tiles loaded from now on",
        default=True)
    dataset_markers: BoolProperty(
        name="Also the datasets not loaded yet (beta)",
        description="Beta. In a tileset that only gathers other tilesets, an Empty for every dataset its "
                    "tileset.json lists, before any tile of it is loaded: a sphere of the dataset's size at its "
                    "centre, named after the dataset. Scene > Origin > Dataset then lists "
                    "them all, so the origin can go to a dataset that is not loaded yet. "
                    "Footprints need it to show every outline",
        default=True, update=_on_dataset_marker_size)
    show_markers: BoolProperty(name="Show", description="Unfold the markers settings", default=False)
    dataset_marker_px: FloatProperty(
        name="Marker size px",
        description="Every dataset Empty also gets a white dot of this radius in pixels in the 3D viewport, whatever the "
                    "distance and the Globe scale, so that a small site shows from space. An Empty cannot be "
                    "drawn larger than a kilometre. Viewport only, not in renders. 0: no dot",
        default=5.0, min=0.0, max=64.0, soft_max=20.0, update=_on_dataset_marker_size)
    dataset_footprints: BoolProperty(
        name="Footprints",
        description="Every dataset whose aggregate gives its extent on the ground (extras.footprint, as 3dtiled "
                    "does) also gets its outline in the 3D viewport, a few pixels wide at any distance, on the "
                    "ellipsoid at the dataset's lowest height. Next to its dot, not instead of it. Viewport only, "
                    "not in renders",
        default=True, update=_on_dataset_marker_size)
    overlays: CollectionProperty(type=OverlayItem)
    active_overlay: IntProperty(default=0)
    overlay_opacity: FloatProperty(
        name="Opacity", description="Opacity of all this entry's raster overlays at once: multiplies each overlay's "
                                    "own Opacity. Live",
        default=1.0, min=0.0, max=1.0, subtype="FACTOR", update=_on_item_overlay_opacity)
    overlay_detail_px: FloatProperty(
        name="Raster detail (px)",
        description="Imagery resolution of this tileset's overlays: one raster pixel covers about this many "
                    "screen pixels (cesium-native's raster screen-space error; Cesium's default is 2). Higher: "
                    "coarser imagery, far fewer downloads, tiles show sooner. Live",
        default=4.0, min=1.0, max=64.0, update=_on_item_overlay_detail)
    use_clipping: BoolProperty(
        name="Clipping",
        description="Cut this tileset with Blender objects: vertical polygons from their "
                    "outlines, or 3D boxes. Meshes, point clouds and splats. Live",
        default=False, update=_on_use_clipping)
    clip_mode: EnumProperty(name="Mode", items=CLIP_MODES, default="KEEP_ANY",
                            update=_on_clip_edit)
    use_blend: BoolProperty(
        name="Terrain blending",
        description="Beta. This tileset is a background (a globe, a terrain layer, Google or Bing 3D Tiles): "
                    "it becomes transparent under every other tileset shown, and their borders fade into it. "
                    "Meshes and point clouds; splats only cut the terrain. cesium-native backend. Live",
        default=False, update=_on_use_blend)
    agg_params: StringProperty(
        name="Parameters",
        description="3dtiled aggregate: more of the server's query, as written in a URL. nest=geodetic or "
                    "nest=mercator choose how the datasets are grouped; only=, exclude= and format= choose "
                    "among them. max_km=20 is the add-on's own: only the datasets up to 20 km wide. "
                    "Empty: the server's defaults",
        default="nest=geodetic")
    agg_forward: BoolProperty(
        name="Pass stream settings to members",
        description="3dtiled aggregate: ask the server to pass the add-on's stream settings on to the member "
                    "tilesets: the Compression below (transform=meshopt) and, with Lean Tiles, lean tiles. Sent as parameters of the aggregate's request: they "
                    "only have an effect if the 3dtiled server forwards them to the members it hands out (its own "
                    "streams, such as I3S layers; never the producers' own tilesets). A server that does not "
                    "ignores them",
        default=False)
    agg_compression: EnumProperty(
        name="Compression",
        description="3dtiled aggregate, with Pass stream settings to members: how the server is asked to "
                    "compress the members' tiles. Only has an effect if the server forwards it to the members",
        items=[("ORIGINAL", "Original", "The tiles as the members serve them"),
               ("MESHOPT", "Meshopt", "transform=meshopt: about a third of the bytes on the wire and in the "
                "cache, for about a millisecond more of decoding a tile")],
        default="MESHOPT")
    agg_lean: BoolProperty(
        name="Lean tiles",
        description="3dtiled aggregate, with Pass stream settings to members: ask for the members' tiles lean, by "
                    "what the scene reads (lean=1, or lean=normals while Read feature metadata is on): no normals, "
                    "vertices welded. For sets of untextured buildings, which then shade flat and build faster; a "
                    "textured photomesh would lose the normals it carries. Only has an effect if the server "
                    "forwards it to the members",
        default=False)
    # folded or not, whether the box is ticked or not (a panel with a checkbox in its header, as Blender's own);
    # ticking a box opens it
    show_properties: BoolProperty(name="Properties", default=True,
                                  description="Unfold the tileset's type, address and own Max SSE")
    show_overlays: BoolProperty(name="Show", description="Unfold the raster overlays", default=False)
    show_clipping: BoolProperty(name="Show", description="Unfold the clipping settings", default=False)
    show_color: BoolProperty(name="Show", description="Unfold the color correction", default=False)
    show_blend: BoolProperty(name="Show", description="Unfold the terrain blending settings", default=False)
    use_color: BoolProperty(
        name="Color correction",
        description="Correct the colors of this tileset in its tile materials: gamma and gain per channel, "
                    "exposure, saturation, contrast. Match Colors fills them from another tileset. Meshes "
                    "and point clouds. Live",
        default=False, update=_on_use_color)
    color_exposure: FloatProperty(
        name="Exposure", description="Stops: +1 doubles the light, -1 halves it",
        default=0.0, soft_min=-3.0, soft_max=3.0, update=_on_color)
    color_gain: FloatVectorProperty(
        name="Gain", description="Red, green, blue: each channel is multiplied by its number",
        size=3, default=(1.0, 1.0, 1.0), min=0.0, soft_max=4.0, update=_on_color)
    color_gamma: FloatVectorProperty(
        name="Gamma", description="Red, green, blue: each channel is raised to this power before the gain. "
                                  "Over 1 darkens the mid tones, under 1 lifts them",
        size=3, default=(1.0, 1.0, 1.0), min=0.1, soft_max=3.0, update=_on_color)
    color_saturation: FloatProperty(
        name="Saturation", description="0 is grey, 1 leaves the colors as they are",
        default=1.0, min=0.0, soft_max=2.0, update=_on_color)
    color_contrast: FloatProperty(
        name="Contrast", description="0 leaves the contrast as it is",
        default=0.0, soft_min=-0.5, soft_max=0.5, update=_on_color)
    color_ref: StringProperty(
        name="Match to",
        description="The tileset whose colors Match Colors brings this one onto: Google Photorealistic "
                    "3D Tiles under a photogrammetry mesh, for one")
    color_ref_pick: EnumProperty(
        name="Match to",
        description="The tileset whose colors Match Colors brings this one onto: Google Photorealistic "
                    "3D Tiles under a photogrammetry mesh, for one. Every other tileset of the list",
        items=_color_ref_items, get=_color_ref_get, set=_color_ref_set, options={'SKIP_SAVE'})
    clip_geometry: BoolProperty(
        name="Also cut in Solid view and exports",
        description="Also delete the mesh faces that are entirely cut (Geometry Nodes), so "
                    "Solid view, snapping and exports see the cut. Faces across the boundary "
                    "stay whole outside the Material and Rendered views. Costs a little: over Rome, "
                    "loads about 5% longer and redraws 2 to 5 ms longer",
        default=True, update=_on_clip_edit)
    clip_polygons: CollectionProperty(type=ClipPolygonItem)
    active_clip: IntProperty(default=0)
    # Image Plane (image_plane): a change of shape or area restarts the plane's stream (its pseudo URL changes);
    # the Height is the root Empty's Z (a driver), so it moves the plane live and can be animated
    plane_shape: EnumProperty(name="Shape", items=PLANE_SHAPES, default="FLAT")
    plane_height: FloatProperty(
        name="Height", description="Image Plane: metres above the scene origin's height (Blender's Z of the flat "
                                   "plane). Moves the plane live, with no reload: it can be keyframed",
        default=0.0, unit="LENGTH", precision=2, update=_on_plane_height)
    show_plane_area: BoolProperty(name="Show", description="Unfold the Image Plane's area", default=False)
    plane_west: FloatProperty(
        name="West", description="Image Plane: west edge of the area, degrees. The overlays without an extent of "
                                 "their own (URL templates, ion, Bing, Google, WMS) are limited to the area; "
                                 "with no area they cover the world", default=0.0, min=-180.0, max=180.0, precision=6)
    plane_south: FloatProperty(name="South", description="Image Plane: south edge of the area, degrees",
                               default=0.0, min=-90.0, max=90.0, precision=6)
    plane_east: FloatProperty(name="East", description="Image Plane: east edge of the area, degrees (less than "
                              "West: across the antimeridian)", default=0.0, min=-180.0, max=180.0, precision=6)
    plane_north: FloatProperty(name="North", description="Image Plane: north edge of the area, degrees",
                               default=0.0, min=-90.0, max=90.0, precision=6)


class TilesSceneProps(PropertyGroup):
    """All tileset streaming settings, stored per-scene."""

    # --- Tileset source ---
    tileset_url: StringProperty(
        name="Tileset URL",
        description="URL to tileset.json (http/https) or local file path",
        default="https://assets.cesium.com/1/tileset.json",
    )

    cesium_ion_token: StringProperty(
        name="Cesium ion Token (this file)",
        description="A Cesium ion token older versions kept in the .blend. Used while "
                    "Preferences > Tokens and Keys has none; Copy to Preferences moves it there",
        subtype='PASSWORD',
        default="",
    )

    # --- Scene origin (ENU anchor) ---
    origin_lat: FloatProperty(
        name="Origin Latitude",
        description="WGS84 latitude of the Blender scene origin (degrees)",
        default=0.0, min=-90.0, max=90.0,
        precision=8, update=_on_origin_edit,
    )
    origin_lon: FloatProperty(
        name="Origin Longitude",
        description="WGS84 longitude of the Blender scene origin (degrees)",
        default=0.0, min=-180.0, max=180.0,
        precision=8, update=_on_origin_edit,
    )
    origin_height: FloatProperty(
        name="Origin Height",
        description="Height above WGS84 ellipsoid at scene origin (metres)",
        default=0.0, update=_on_origin_edit,
    )
    origin_text: StringProperty(
        name="Paste",
        description="Paste 'latitude, longitude[, height]' with full precision: the three fields "
                    "above are single precision (up to 0.7 m at longitude 150), this is not",
        default="", update=_on_origin_text)
    origin_text_status: StringProperty(default="", options={'SKIP_SAVE'})
    # one choice over origin_mode and use_scene_georef, which keep what is saved
    location_choice: EnumProperty(
        name="Where Is the Scene",
        description="Where the scene origin, the point of the Earth at Blender's origin, comes "
                    "from",
        items=LOCATION_CHOICES, get=_get_location_choice, set=_set_location_choice)
    origin_entry_in: EnumProperty(
        name="Coordinates In", description="What the pasted coordinates are: latitude / longitude, "
                                           "or "
                                           "easting / northing in a projected CRS, converted to "
                                           "latitude / "
                                           "longitude",
        items=CRS_CHOICES, default="SCENE")
    origin_epsg: StringProperty(
        name="EPSG", description="A projected CRS as an EPSG code (7856, or EPSG:7856), for "
                                 "Coordinates In. "
                                 "Needs pyproj (WGS84 UTM and Web Mercator also work without it "
                                 "when a GIS add-on's own maths is there)",
        default="")
    origin_mode: EnumProperty(
        name="Origin",
        description="How the scene origin (ENU anchor) is chosen when streaming starts",
        items=[
            ("AUTO", "Auto",
             "Centre on the first tileset; later starts keep the current origin when the "
             "new tileset is within 'Reuse within' km of it (CloudCompare-style)", 0),
            # 1 was "Keep current": Custom does the same, its fields hold the current origin
            ("CUSTOM", "Custom", "Use the latitude / longitude / height entered below. They hold the current "
             "origin, so switching from Auto keeps it where it is", 2),
            ("SEARCH", "Search place", "Find a place by name (Photon, OpenStreetMap) and put the "
             "origin on the ground there; until a place is picked, behaves like Auto", 3),
            ("DATASET", "Dataset", "Put the origin at a dataset of a tileset of tilesets, picked by the "
             "name of its Empty (cesium-native backend, 'An Empty per dataset'); until one is "
             "picked, behaves like Auto", 4),
        ],
        default="AUTO",
    )
    origin_dataset: StringProperty(
        name="Dataset",
        description="Name of a dataset's Empty: the scene origin goes to its centre, at its height "
                    "(the Empty's Location Z included), and a running stream restarts there. The list "
                    "holds the datasets loaded so far in this session",
        default="", search=_dataset_names, update=_on_origin_dataset)
    place_query: StringProperty(
        name="Place", description="Place name to search (Enter runs the search)",
        default="", update=_on_place_query)
    place_status: StringProperty(default="", options={'SKIP_SAVE'})
    origin_place: StringProperty(name="Place", description="Name of the picked place", default="")
    origin_reuse_km: FloatProperty(
        name="Reuse within (km)",
        description="Auto mode: keep the existing origin if the new tileset centre is "
                    "closer than this",
        default=10.0, min=0.0, max=20000.0,
    )
    origin_valid: BoolProperty(default=False, options={'HIDDEN'})
    use_scene_georef: BoolProperty(
        name="Use Scene Georeference",
        description="When the scene has a georeference (its SRID, crs x and crs y, or the anchor "
                    "point of the scene's project), put the scene origin there; with a CRS, fit "
                    "each tileset's root Empty to that map projection: rotation, scale and offset, "
                    "so tiles line up with data other tools placed in it. Needs pyproj, or a GIS "
                    "add-on able to reproject the CRS offline",
        default=True, update=_on_use_scene_georef)

    # --- LOD / traversal ---
    max_screen_space_error: FloatProperty(
        name="Max SSE",
        description="Screen-space error threshold in pixels for every tileset without "
                    "its own (Override Max SSE); lower = finer tiles. Live while streaming",
        default=16.0, min=1.0, max=512.0,
        update=_on_global_sse,
    )
    max_concurrent_requests: IntProperty(
        name="Concurrent Requests",
        description="Tiles requested at once, per tileset. cesium-native: tile loads in flight "
                    "(download and decoding), live; 20 is its own default. Python backend: "
                    "parallel downloads, applied at the next Start",
        default=20, min=1, max=64, update=_on_concurrent_requests,
        **_pref_backed("max_concurrent_requests", 20),
    )
    max_loaded_tiles: IntProperty(
        name="Max Loaded Tiles",
        description="Evict least-recently-wanted hidden tiles beyond this count",
        default=500, min=10, max=5000, **_pref_backed("max_loaded_tiles", 500),
    )
    load_distance: FloatProperty(
        name="Load Distance (m)",
        description="Tiles beyond this distance from the camera are culled",
        default=20000.0, min=100.0,
    )
    foveated_cone: FloatProperty(
        name="Foveation cone",
        description="Fraction of the view half-angle around the view centre that gets "
                    "priority: tiles there load first and keep the full SSE (CesiumJS "
                    "foveatedConeSize). Python backend; cesium-native has its own",
        default=0.3, min=0.0, max=1.0,
    )
    foveated_relaxation: FloatProperty(
        name="Edge SSE relaxation",
        description="Python backend: how much the SSE threshold grows for tiles outside "
                    "the cone (0 = same detail everywhere, 2 = up to 3x coarser at the edges)",
        default=0.0, min=0.0, max=8.0,
    )
    hide_relation_lines: BoolProperty(
        name="Hide relation lines",
        description="Turn off the dashed object→parent lines overlay in every 3D viewport, "
                    "now and when streaming starts (it is a per-viewport overlay, not per "
                    "object)",
        default=True, update=_on_relation_lines,
    )
    native_cache_mb: IntProperty(
        name="cesium-native cache (MB)",
        description="Not a cap on what is shown. cesium-native only uses it to decide how "
                    "many tiles to keep once they are no longer shown, so that returning to "
                    "a view is instant. Tiles in view are never dropped, even far over the "
                    "limit. Counts cesium-native's own copy in RAM, not Blender's meshes or "
                    "GPU memory. Applies at the next Start",
        default=512, min=0, soft_max=8192, **_pref_backed("native_cache_mb", 512),
    )
    detail_falloff: FloatProperty(
        name="Detail Falloff (m)",
        description=(
            "Dynamic SSE: the refinement threshold grows with distance, "
            "thr = SSE * (1 + dist / falloff). Lower = coarser far away"
        ),
        default=600.0, min=10.0, max=1_000_000.0,
    )
    imports_per_tick: IntProperty(
        name="Imports per tick",
        description="Tiles built per 50 ms tick of the streaming loop (update and draw of the "
                    "viewport): lower keeps the UI smoother while loading, higher fills the view "
                    "faster. Converged renders wait for every tile whatever it is. Live",
        default=4, min=1, max=16, **_pref_backed("imports_per_tick", 4),
    )
    max_elements_m: FloatProperty(
        name="Max points / vertices (millions)",
        description="Cap on the points and mesh vertices shown, all tilesets together. "
                    "Over it, every tileset is streamed coarser (its SSE is multiplied) until "
                    "the view fits; detail returns when there is room. 0 = no cap. Live",
        default=0.0, min=0.0, soft_max=100.0, step=50, precision=1,
        **_pref_backed("max_elements_m", 0.0),
    )
    nav_build_ms: FloatProperty(
        name="Build budget while navigating (ms)",
        description="While the view moves (and 0.3 s after), tile building gets this many "
                    "milliseconds per tick instead of the Imports / tick budget, so orbiting "
                    "stays fluid; loading catches up once the view rests. 0 = no change",
        default=8.0, min=0.0, max=200.0, **_pref_backed("nav_build_ms", 8.0),
    )
    gather_ms: FloatProperty(
        name="Gather tiles for (ms)",
        description="With the view at rest, tiles that finish loading are gathered for this long, then built "
                    "and shown together: Blender updates the scene and redraws once for the batch, in fewer and "
                    "longer steps. Measured over Rome it builds as many tiles and makes each wait for the mouse "
                    "longer (the redraw costs per tile shown, not per step): 0, the default, builds tiles at "
                    "every step. While the view moves, tiles are gathered for 150 ms whatever this says. "
                    "Renders are not affected",
        default=0.0, min=0.0, max=2000.0, step=1000, precision=0,
        **_pref_backed("gather_ms", 0.0),
    )
    idle_batches: BoolProperty(
        name="Longer steps while idle",
        description="While nobody clicks, turns the wheel or presses a key and the view is at rest, a step of "
                    "the streaming loop builds tiles for as long as Blender took to update and redraw after "
                    "the last ones (up to five times the Imports / tick budget): the view fills faster "
                    "and updates about twice a second. A click, the wheel or a key brings the short steps "
                    "back; moving the mouse does not",
        default=True, **_pref_backed("idle_batches", True),
    )
    auto_relight: BoolProperty(
        name="Shared shader nodes",
        description="Put the shared 'OGC3D Relight' node group in every tile material, "
                    "loaded and streamed later (roughness / gold mask / shadow lift derived "
                    "from the albedo). Off restores the plain material and keeps the group",
        default=False, update=_on_relight,
    )
    comp_enabled: BoolProperty(
        name="Beauty compositor nodes",
        description="Use the 'OGC3D Beauty' compositor tree on this scene (edges, AO, grade, "
                    "haze, glare), shown in Rendered viewport shading. Off detaches it and "
                    "keeps the tree",
        default=False, update=_on_comp_enabled,
    )
    point_display: EnumProperty(
        name="Point display",
        description="How vertex-only (pnts / glTF POINTS) tiles are shown",
        items=[
            ("POINTS", "Spheres",
             "Blender point cloud: each point a sphere in Cycles and EEVEE (cheapest). Coloured in Material Preview / Rendered; "
             "Solid mode draws them with the material colour only"),
            ("MESH", "Tetrahedra",
             "Each point becomes a 4-vertex tetrahedron. Also coloured in Solid mode "
             "(set Viewport Shading → Color → Attribute); ~4x the geometry"),
            ("DISCS", "Discs",
             "Each point becomes an 8-gon disc instance, oriented along the point's "
             "glTF normal when the tile has one, otherwise facing the view. Coloured "
             "in Material Preview / Rendered"),
        ],
        default="POINTS",
        update=_on_point_display,
    )
    shadeless: BoolProperty(
        name="Shadeless",
        description="Show every tile's colours as they are, without any light: lamps, sun and world do "
                    "nothing and nothing casts shadows. For photogrammetry and scans that already carry the "
                    "light they were captured in. With the shared shader nodes it sets their Baked Light to 1. "
                    "Live",
        default=False,
        update=_on_shadeless,
    )
    xray: BoolProperty(
        name="X-ray",
        description="Show point clouds and Gaussian splats (and meshes, with Meshes) as an X-ray: every point "
                    "adds a little light and hides nothing, so walls seen edge-on, vaults and the far side "
                    "of a building show through. Needs a dark background (World colour, or a transparent film over "
                    "black); best in Eevee. Live",
        default=False,
        update=_on_xray,
    )
    xray_strength: FloatProperty(
        name="Strength",
        description="Light added by each point, and by each mesh face seen edge-on. Lower it where the cloud is "
                    "dense, or many walls line up, and it burns to white",
        default=0.3, min=0.001, soft_max=2.0, max=50.0, precision=3, update=_on_xray_params,
    )
    xray_radius: FloatProperty(
        name="Splat radius (m)",
        description="Radius of the points Gaussian splats become while X-ray is on (point clouds keep the "
                    "size their display gives them)",
        default=0.05, min=0.001, soft_max=1.0, max=50.0, precision=3, update=_on_xray_params,
    )
    xray_meshes: BoolProperty(
        name="Meshes",
        description="X-ray the mesh tiles as well as points and splats: every face adds its texture colour as light and hides nothing, "
                    "front and back faces alike, so rooms, corridors and the far walls show through. Live",
        default=True,
        update=_on_xray,
    )
    xray_mesh_edge: FloatProperty(
        name="Mesh edges",
        description="0: every face adds the same light, as a double exposure of the textures. Higher: faces "
                    "seen edge-on (walls, outlines) stand out and faces turned to you fade",
        default=3.0, min=0.0, soft_max=4.0, max=16.0, precision=2, update=_on_xray_params,
    )
    xray_tint: FloatVectorProperty(
        name="Tint", subtype="COLOR", size=3, min=0.0, max=1.0, default=(0.55, 0.8, 1.0),
        description="Colour of the X-ray when Tint amount is above 0", update=_on_xray_params,
    )
    xray_tint_amount: FloatProperty(
        name="Tint amount",
        description="0: every tile keeps its own colours. 1: one colour for all, the tint, as on a radiograph. "
                    "In between: a mix of the two",
        default=0.0, min=0.0, max=1.0, subtype="FACTOR", update=_on_xray_params,
    )
    point_radius_mode: EnumProperty(
        name="Point radius",
        description="How the display radius of points is chosen",
        items=[
            ("ADAPTIVE", "Attenuated (spacing, px clamp)",
             "Per-tile spacing x Point scale, then clamped between Min / Max pixels on "
             "screen: coarse tiles get bigger points, far points never vanish, near points "
             "never bloat. One size per tile, as CesiumJS' point cloud attenuation; "
             "Potree's adaptive size goes per point"),
            ("AUTO", "Per tile (spacing)",
             "0.6 x the tile's mean point spacing x Point scale: coarse ADD-refined "
             "tiles get bigger points than fine ones"),
            ("UNIFORM", "Uniform", "One radius for every point of every tile"),
            ("SCREEN", "Screen pixels",
             "Constant size on screen: radius = pixels x distance to the eye (viewport while "
             "streaming, scene camera when rendering), clamped to Min / Max metres. "
             "Like 3DTilesRendererJS' point size with attenuation"),
        ],
        default="ADAPTIVE",
        update=_on_point_radius,
    )
    point_adaptive: BoolProperty(
        name="Adaptive size under finer tiles (beta)",
        description="Point clouds that add detail (ADD refinement, as Potree octrees streamed by 3dtiled): a "
                    "coarse tile stays on screen under its finer tiles. With this on, its points shrink to the "
                    "finer spacing where finer tiles are shown, and keep their size where none is, so a dense "
                    "area is no longer speckled with large coarse points. Per point, as Potree's adaptive size. "
                    "Not in Uniform or Screen pixels mode. Live",
        default=True, update=_on_point_radius,
    )
    point_adapt_min_px: FloatProperty(
        name="Min size (px)", description="Attenuated mode: points never smaller than this on screen",
        default=4.0, min=0.0, max=64.0, update=_on_point_radius,
    )
    point_adapt_max_px: FloatProperty(
        name="Max size (px)", description="Attenuated mode: points never larger than this on screen",
        default=12.0, min=0.5, max=256.0, update=_on_point_radius,
    )
    point_px: FloatProperty(
        name="Point size (px)", description="Screen mode: point diameter in pixels",
        default=4.0, min=0.5, max=64.0, update=_on_point_radius,
    )
    point_px_min_m: FloatProperty(
        name="Min radius (m)", default=0.005, min=0.0, max=10.0, update=_on_point_radius,
    )
    point_px_max_m: FloatProperty(
        name="Max radius (m)", default=2.0, min=0.01, max=100.0, update=_on_point_radius,
    )
    comp_edges: EnumProperty(
        name="Edges",
        description="Edge darkening in the beauty compositor",
        items=[
            ("EDL", "Eye-dome lighting", "From the depth pass: silhouettes and concavities, "
                                         "ignores flat tile borders"),
            ("NORMAL", "Normal creases", "Sobel on the normal pass: ink-like creases, also traces "
                                         "tile borders where per-tile normals disagree"),
            ("BOTH", "Both", "Multiply both"),
        ],
        default="EDL",
        update=_on_comp,
    )
    comp_edl_strength: FloatProperty(
        name="EDL strength", description="Eye-dome lighting: how dark a pixel behind its "
                                         "neighbourhood gets (0 = off)",
        default=4.0, min=0.0, max=30.0, update=_on_comp,
    )
    comp_crease_strength: FloatProperty(
        name="Crease strength", description="Normal-pass Sobel creases: ink darkness (0 = off)",
        default=1.0, min=0.0, max=5.0, update=_on_comp,
    )
    comp_ao: FloatProperty(
        name="AO", description="Ambient-occlusion pass multiply (0 = off)",
        default=0.5, min=0.0, max=1.0, update=_on_comp,
    )
    comp_haze: FloatProperty(
        name="Haze", description="Mist-pass haze towards a pale sky colour (0 = off)",
        default=0.35, min=0.0, max=1.0, update=_on_comp,
    )
    point_radius: FloatProperty(
        name="Point radius (m)", description="Uniform point radius",
        default=0.08, min=0.001, max=50.0, update=_on_point_radius,
    )
    blend_dataset_fade: FloatProperty(
        name="Dataset fade",
        description="Terrain blending: metres over which a dataset fades in from its border, so that its edge "
                    "dissolves into the terrain. 0: the dataset keeps its hard edge",
        default=20.0, min=0.0, soft_max=200.0, unit="LENGTH", update=_on_blend)
    blend_terrain_inset: FloatProperty(
        name="Terrain inset",
        description="Terrain blending: metres inside a dataset's border where the terrain is still whole. "
                    "Raise it with Dataset fade, so that the terrain is there behind the faded border",
        default=10.0, min=0.0, soft_max=200.0, unit="LENGTH", update=_on_blend)
    blend_terrain_fade: FloatProperty(
        name="Terrain fade",
        description="Terrain blending: metres over which the terrain fades out past the inset. 0: a sharp cut",
        default=10.0, min=0.0, soft_max=200.0, unit="LENGTH", update=_on_blend)
    blend_auto: BoolProperty(
        name="Auto",
        description="Terrain blending: the three distances follow the size of the smallest dataset shown: it "
                    "fades over 5% of its width, and the terrain goes over the inner half of that band",
        default=True, update=_on_blend)
    blend_keep_below: BoolProperty(
        name="Keep terrain below",
        description="Terrain blending: the terrain stays where it lies under the dataset, as the ground seen "
                    "through a sparse point cloud or under a dataset that floats. Only the terrain that would "
                    "poke through the dataset goes",
        default=True, update=_on_blend)
    blend_below_margin: FloatProperty(
        name="Margin",
        description="Terrain blending: the terrain is kept when it is at least this far under the lowest point "
                    "of the dataset above it. Raise it when terrain still shows through the dataset's ground",
        default=2.0, min=0.0, soft_max=50.0, unit="LENGTH", update=_on_blend)
    read_metadata: BoolProperty(
        name="Read feature metadata",
        description="Keep each tile's feature table: columns become vertex attributes "
                    "(meta_<column>, usable in shaders and Geometry Nodes) and the text "
                    "goes in a per-tile lookup. For the tiles loaded from then on: while streaming, "
                    "Reload Tiles with their Properties appears under it. cesium-native backend and "
                    "Direct mesh",
        default=False,
    )
    meta_color: BoolProperty(
        name="Color tiles by",
        description="Mix a per-class or per-value color into every tile material",
        default=False, update=_on_meta_color,
    )
    meta_source: EnumProperty(
        name="Color by",
        description="What drives the colors",
        items=[
            ("COLUMN", "Property", "A property of the tiles, read with their metadata: classification, "
                                   "intensity, any vertex, feature or texture property. Classes get a palette, "
                                   "numbers go through the Color Ramp, and 'feature id' gives one color per "
                                   "feature (a building, say)"),
            ("ELEVATION", "Elevation", "Height above the ellipsoid, through the Color Ramp. Read in the "
                                       "material, so it needs no metadata; true metres at any world scale of "
                                       "the Globe"),
            ("OBJECT", "Tile", "One random color per tile: shows how a tileset is cut into tiles and which "
                               "level of detail is loaded where"),
            ("TILESET", "Tileset", "One color per tileset, and per dataset of an aggregate (with An Empty per "
                                   "dataset): tells apart what comes from where"),
        ],
        default="COLUMN", update=_on_meta_source,
    )
    meta_tile_by: EnumProperty(
        name="Tile color",
        description="What a tile's color shows. None of these needs metadata",
        items=[
            ("RANDOM", "Random", "One random color per tile: how the tileset is cut into tiles"),
            ("LEVEL", "Level", "Depth of the tile below the root, through the Color Ramp: which level of "
                               "detail is loaded where"),
            ("ERROR", "Error", "The tile's geometric error in metres, through the Color Ramp on a log scale. "
                               "Leaves declare 0 and show as a millimetre"),
        ],
        default="RANDOM", update=_on_meta_source,
    )
    meta_column: StringProperty(
        name="Column", description="Metadata column that drives the colors",
        update=_on_meta_column,
    )
    meta_strength: FloatProperty(
        name="Strength", description="0 = the tile's own colors, 1 = metadata colors only",
        default=1.0, min=0.0, max=1.0, subtype="FACTOR", update=_on_meta_strength,
    )
    meta_range_custom: BoolProperty(
        name="Custom range",
        description="Set which values the Color Ramp spans, for a number column such as LiDAR "
                    "intensity. Live",
        default=False, update=_on_meta_range_custom,
    )
    meta_range_min: FloatProperty(name="Min", description="Value at the start of the ramp. Live",
                                  default=0.0, update=_on_meta_range)
    meta_range_max: FloatProperty(name="Max", description="Value at the end of the ramp. Live",
                                  default=1.0, update=_on_meta_range)
    meta_all_columns: BoolProperty(
        name="Keep every property as an attribute",
        description="Keep every property as a vertex attribute (meta_<name>), for Geometry Nodes or your "
                    "own shaders, not only the one picked above. One float per vertex per property: "
                    "about 40 MB per column on 10 M vertices",
        default=False, update=_on_meta_column,
    )
    voxel_display: EnumProperty(
        name="Voxels",
        description="How voxel tiles are shown. Applies to tiles loaded after the next Start",
        items=(("FACES", "Blocks", "Opaque mesh of the cell faces next to empty space: crisp. "
                                   "Best for classes"),
               ("VOLUME", "Volume (see-through)", "OpenVDB Volume per box tile: soft, see-through. "
                                                  "Best for continuous fields. No clipping"),
               ("PROJECT", "Color other tilesets", "Show nothing for the voxel tiles: every other "
                                                   "tile's material reads the voxel under each pixel. "
                                                   "Box tiles only")),
        default="FACES", update=_on_voxel_project,
    )
    phase_year: IntProperty(
        name="Year", description="Show the phases built by this year",
        default=2030, min=-5000, max=3000, update=_on_phase_year,
    )
    voxel_mix: FloatProperty(
        name="Voxel color",
        description="0 = the tile's own texture or vertex color, 1 = the voxel class only",
        default=0.6, min=0.0, max=1.0, subtype="FACTOR", update=_on_voxel_project,
    )
    voxel_cut: BoolProperty(
        name="Keep only inside voxels",
        description="Pixels outside all voxels turn transparent: a boolean intersect with "
                    "the voxel tileset, the geometry stays as it is",
        default=False, update=_on_voxel_project,
    )
    voxel_exaggeration: FloatProperty(
        name="Voxel height scale",
        description="Stretch voxel tiles vertically around the tileset's center, for thin "
                    "datasets. They no longer line up with other data. Applies after the next Start",
        default=1.0, min=0.01, soft_max=200.0,
    )
    voxel_opacity: FloatProperty(
        name="Volume opacity",
        description="Density of voxel Volumes: 1 is about one optical depth per cell",
        default=0.5, min=0.0, soft_max=5.0, update=_on_voxel_opacity,
    )
    meta_columns: CollectionProperty(type=MetaColumnItem)
    meta_classes: CollectionProperty(type=MetaClassItem)
    clip_materials: BoolProperty(
        name="Clip materials to viewport region",
        description="Copy the 3D viewport's clipping region (Alt+B) into every tile "
                    "material so Material Preview and Rendered clip too (EEVEE ignores "
                    "the region itself); follows Alt+B on / off while enabled",
        default=True, update=_on_clip_materials,
    )
    backface_mode: EnumProperty(
        name="Faces",
        description="Back-face handling of every tile material (EEVEE and Cycles)",
        items=[
            ("DOUBLE", "Force double-sided", "Never cull back faces: clipped or open meshes "
                                            "show their inside"),
            ("SINGLE", "Force single-sided", "Cull back faces everywhere"),
            ("MATERIAL", "Material setting", "Keep what the tile declared (glTF doubleSided; "
                                             "most photogrammetry exports are single-sided)"),
            ("COLOR", "Colour back faces", "Double-sided, the back faces painted with one flat colour: "
                                           "the inside of a clipped or open mesh shows as such. Below 1, its "
                                           "alpha lets what is behind show through"),
        ],
        default="DOUBLE", update=_on_backface_mode,
    )
    backface_color: FloatVectorProperty(
        name="Back-face colour", subtype="COLOR", size=4, min=0.0, max=1.0, default=(0.55, 0.08, 0.06, 1.0),
        description="Colour of the back faces when Faces is Colour back faces. Its alpha: 1 opaque, "
                    "0 invisible (as if culled), in between see-through",
        update=_on_backface_color,
    )
    tile_geometry: BoolProperty(
        name="Shared geometry nodes",
        description="Put the shared 'OGC3D Tile Geometry' Geometry Nodes modifier on every "
                    "tile (loaded and streamed later), first in the stack, so one graph "
                    "edits the geometry of all tiles; starts as a pass-through",
        default=False, update=_on_tile_geometry,
    )
    tile_shaders: EnumProperty(
        name="Tile materials",
        description="When the nodes of Color correction and Terrain blending are put in the tile materials. "
                    "Blender goes through a material again each time nodes are added to it: seconds of frozen "
                    "viewport for a thousand tiles. Applies to the tiles that load from now on",
        items=TILE_SHADERS,
        **_pref_backed("tile_shaders", "ALWAYS", [k for k, _n, _d in TILE_SHADERS]),
    )
    view_source: EnumProperty(
        name="Stream for",
        description="Which view decides tile selection and LOD",
        items=[
            ("VIEWPORT", "3D viewport", "The largest 3D viewport (interactive use)"),
            ("CAMERA", "Scene camera", "The active scene camera at the render resolution "
                                       "(scrubbing the timeline re-selects tiles)"),
            ("OBJECT", "Chosen camera", "A camera object of your choice, at the render resolution: "
                                        "tiles are selected for it while you look at the result "
                                        "from anywhere in the viewport"),
            ("COLLECTION", "Cameras of a collection",
             "Every camera of a collection at once, each at the render resolution (panoramic ones "
             "all around): the tiles each of them needs load together. For several panoramas, or "
             "cameras placed along an animation to keep the detail of a whole path. cesium-native only"),
        ],
        default="VIEWPORT",
    )
    view_collection: bpy.props.PointerProperty(
        name="Cameras", type=bpy.types.Collection,
        description="Collection whose cameras (children collections included, hidden ones too) all select "
                    "tiles when 'Stream for' is 'Cameras of a collection'",
    )
    view_collection_viewport: BoolProperty(
        name="And the viewport",
        description="Select tiles for the 3D viewport too, besides the cameras of the collection",
        default=False,
    )
    path_camera_count: IntProperty(
        name="Cameras",
        description="How many cameras Cameras Along the Animation places, spread evenly over the frame range",
        default=12, min=2, max=64,
    )
    view_camera: bpy.props.PointerProperty(
        name="Camera", type=bpy.types.Object, poll=_camera_poll,
        description="Camera that selects the tiles when 'Stream for' is 'Chosen camera'. Move it, "
                    "or animate it, and the tiles follow",
    )
    render_settle_s: FloatProperty(
        name="Settle time",
        description="Converged animation render: seconds without any tile change (and an "
                    "empty queue) before a frame is rendered",
        default=1.0, min=0.0, max=60.0,
    )
    render_warmup_s: FloatProperty(
        name="Warm-up",
        description="Converged animation render: minimum wait before the first frame (empty "
                    "scene, cold cache); later frames only need the settle time because a "
                    "smooth camera path changes little between frames",
        default=10.0, min=0.0, max=600.0,
    )
    render_converge_cli: BoolProperty(
        name="Wait for tiles in Blender renders",
        description="F12, Ctrl+F12 and blender -b file.blend -a (or -f): before each frame renders, stream "
                    "for the scene camera and wait until its tiles have loaded (Settle time, Max wait). "
                    "In the window a stream must be running; the command line starts one (Warm-up)",
        default=True,
    )
    render_max_wait_s: FloatProperty(
        name="Max wait",
        description="Converged animation render: render the frame anyway after this many "
                    "seconds, even if tiles are still arriving",
        default=120.0, min=1.0, max=3600.0,
    )
    relight_gold: BoolProperty(
        name="Gold transfer",
        description="Relight: metallic / glossy treatment of yellow, saturated albedo",
        default=False, update=_on_relight_gold,
    )
    comp_stable_viewport: BoolProperty(
        name="Stable viewport",
        description="While the beauty compositor is on, render the viewport with a single "
                    "TAA sample: EEVEE jitters each accumulated sample by a sub-pixel offset "
                    "and the Depth / Normal passes are not accumulated, so EDL and creases "
                    "shimmer by 1 px until convergence. One sample = no shimmer, no AA",
        default=True, update=_on_comp_stable,
    )
    comp_prev_taa: IntProperty(default=0, options={'HIDDEN'})
    point_scale: FloatProperty(
        name="Point scale",
        description="Multiplier on the per-tile point radius (radius = 0.6 x mean point spacing)",
        default=1.0, min=0.05, max=20.0,
        update=_on_point_scale,
    )
    use_disk_cache: BoolProperty(
        name="Disk cache",
        description="Keep unwrapped GLBs in %LOCALAPPDATA%/blender_ogc3dtiles/cache",
        default=True, **_pref_backed("use_disk_cache", True),
    )

    # --- Tile bounds (debug overlay, tile_bounds.py) ---
    tile_bounds: EnumProperty(
        name="Tile Bounds",
        description="Draw a wire outline around every visible tile, in the 3D view only "
                    "(not in renders): shows how the tileset is cut into tiles and which "
                    "ones streaming keeps",
        items=[
            ("OFF", "Off", "No outlines"),
            ("OBJECT", "Tile objects", "Each tile object's bounding box: what the tile "
             "actually holds. Meshes, point clouds and splats"),
            ("VOLUME", "3D Tiles volumes", "The bounding volume the tileset declares for "
             "each tile (box, region or sphere), which can be larger than what it holds. "
             "cesium-native backend"),
        ],
        default="OFF", update=_on_tile_bounds,
    )
    tile_bounds_random: BoolProperty(
        name="Random Colours", description="One random colour per tile",
        default=False, update=_on_tile_bounds_look,
    )
    tile_bounds_color: FloatVectorProperty(
        name="Colour", subtype="COLOR", size=4, min=0.0, max=1.0,
        default=(1.0, 0.45, 0.05, 1.0), update=_on_tile_bounds_look,
    )
    tile_bounds_width: FloatProperty(
        name="Line Width", description="Line width in pixels",
        default=1.5, min=0.5, max=8.0, update=_on_tile_bounds_look,
    )
    tile_bounds_depth: BoolProperty(
        name="Hidden by Geometry", description="Boxes behind the tiles are hidden; off draws "
                    "every box in front",
        default=False, update=_on_tile_bounds_look,
    )

    # --- Tileset list (several sources at once) ---
    tilesets: CollectionProperty(type=TilesetItem)
    active_tileset: IntProperty(default=0)

    # --- State (internal) ---
    is_streaming: BoolProperty(
        name="Streaming Active",
        default=False,
        options={'HIDDEN', 'SKIP_SAVE'},    # a reopened file has no stream: it must not say it streams
    )
    status_text: StringProperty(
        name="Status",
        default="Idle",
        options={'HIDDEN'},
    )
    tiles_loaded: IntProperty(default=0, options={'HIDDEN'})
    tiles_pending: IntProperty(default=0, options={'HIDDEN'})


def register():
    print("[OGC3DTiles] registering TilesSceneProps...")
    bpy.utils.register_class(ScatterClassItem)
    bpy.utils.register_class(OverlayItem)
    bpy.utils.register_class(ClipPolygonItem)
    bpy.utils.register_class(MetaColumnItem)
    bpy.utils.register_class(MetaClassItem)
    bpy.utils.register_class(TilesetItem)
    bpy.utils.register_class(TilesSceneProps)
    bpy.types.Scene.ogc3dtiles = bpy.props.PointerProperty(type=TilesSceneProps)
    print("[OGC3DTiles] TilesSceneProps registered OK")


def unregister():
    del bpy.types.Scene.ogc3dtiles
    bpy.utils.unregister_class(TilesSceneProps)
    bpy.utils.unregister_class(MetaClassItem)
    bpy.utils.unregister_class(MetaColumnItem)
    bpy.utils.unregister_class(TilesetItem)
    bpy.utils.unregister_class(ClipPolygonItem)
    bpy.utils.unregister_class(OverlayItem)
    bpy.utils.unregister_class(ScatterClassItem)
