"""Tileset library: JSON files listing ready-to-stream tileset entries.

A library lives wherever the team keeps it (a personal file, a NAS share)
and holds the entries' URLs and keys, so share links never sit in the
add-on or its repository. Several files can be listed in the preferences
(``;``-separated). Format::

    {"version": 1,
     "tilesets": [
       {"name": "San Pietro", "kind": "TILESET", "url": "https://...",
        "ion_asset_id": 0, "ion_token": "", "use_own_sse": false, "max_sse": 16.0,
        "use_overlays": false, "group": "Rome", "notes": "", "content": "MESH",
        "overlays": [{"name": "OSM", "kind": "URL", "url": "...", ...}]}
     ],
     "overlays": [
       {"name": "Google satellite", "kind": "GOOGLE", "key": "...", "layer": "satellite"}
     ]}

An entry of ``kind`` AGGREGATE is a 3dtiled aggregate set: its ``url`` is a set name (``opendata``) or the
path of a manifest file, ``agg_params`` more of the server's query, and ``agg_forward`` /
``agg_compression`` (ORIGINAL or MESHOPT) whether the stream settings are passed on to the members. The public sets in BUILTIN_TILESETS
are offered next to the libraries' entries. Their names hold no dataset count: the picker asks the server
(aggregate_counts), as the sets grow.

The top-level ``overlays`` are raster overlay presets, offered next to the
key-less ones below by the overlay list's library button.

``content`` (MESH, POINTS, SPLATS or VOXELS) is optional; without it the type is guessed
from the entry's words. No bpy here: entries convert from / to anything with the TilesetItem /
OverlayItem attribute names.
"""
from __future__ import annotations

import json
import os
import tempfile
from urllib.parse import quote

VERSION = 1
ITEM_FIELDS = ("name", "kind", "url", "ion_asset_id", "ion_token", "use_own_sse",
               "max_sse", "use_overlays", "agg_params", "agg_forward", "agg_compression", "agg_lean",
               "overlay_detail_px", "overlay_opacity",
               "plane_shape", "plane_height", "plane_west", "plane_south", "plane_east", "plane_north")
OVERLAY_FIELDS = ("name", "kind", "url", "key", "layer", "style", "matrix_set",
                  "image_format", "min_level", "max_level", "enabled", "alpha", "water",
                  "geojson_color", "geojson_stroke", "line_width")
SCATTER_CLASS_FIELDS = ("name", "enabled", "color", "tolerance", "density", "max_per_tile", "size", "align")
# entries saved with one scatter colour per overlay (before classes): their keys, as class fields
_OLD_SCATTER = {"scatter_color": "color", "scatter_tolerance": "tolerance", "scatter_density": "density",
                "scatter_max": "max_per_tile", "scatter_size": "size"}


BUILTIN_OVERLAYS = (
    {"name": "OpenStreetMap", "kind": "URL",
     "url": "https://tile.openstreetmap.org/{z}/{x}/{y}.png", "max_level": 19},
    {"name": "Esri World Imagery", "kind": "URL",
     "url": "https://server.arcgisonline.com/ArcGIS/rest/services/World_Imagery/MapServer/"
            "tile/{z}/{y}/{x}?blankTile=false", "max_level": 19},   # 404 past its imagery, not a grey tile
    {"name": "IGN orthophotos, France (WMTS)", "kind": "WMTS", "url": "https://data.geopf.fr/wmts",
     "layer": "ORTHOIMAGERY.ORTHOPHOTOS", "style": "normal", "matrix_set": "PM",
     "image_format": "image/jpeg", "max_level": 19},
    {"name": "IGN orthophotos, France (WMS)", "kind": "WMS", "url": "https://data.geopf.fr/wms-r",
     "layer": "ORTHOIMAGERY.ORTHOPHOTOS", "image_format": "image/jpeg", "max_level": 19},
    # Cesium's own low-resolution world, a TMS in geographic tiles (EPSG:4326, levels 0 to 2)
    {"name": "Natural Earth II (TMS)", "kind": "TMS",
     "url": "https://cdn.jsdelivr.net/npm/cesium@1.120.0/Build/Cesium/Assets/Textures/NaturalEarthII",
     "max_level": 2},
    # a georeferenced map of 1729 from a IIIF image, warped by Allmaps into XYZ tiles: an Image Plane's demo
    {"name": "Venice 1729, Allmaps (XYZ)", "kind": "URL",
     "url": "https://allmaps.xyz/{z}/{x}/{y}.png?url=https%3A%2F%2Fannotations.allmaps.org%2Fmaps%2F9d7b7a5682e89f4d",
     "max_level": 19},
)

_DEMO = "Demo samples"
API_KEY_PLACEHOLDER = "YOUR_API_KEY"   # in an entry's URL: the user puts their own key there before Start
_STREAM = "https://3dtiled.iconem.com/stream/tileset.json"   # 3dtiled: a Potree or COPC cloud as 3D Tiles
_CESIUM = "https://raw.githubusercontent.com/CesiumGS/cesium/1.136/"    # a tag, so the samples cannot move


def _upgraded(url: str) -> str:
    """A 3D Tiles 1.0 tileset whose b3dm hold glTF 1.0 (which cesium-native refuses), through 3dtiled's
    3dtiles-tools route that rewrites every tile as glTF 2.0 on the way (not cached on the server)."""
    return "https://3dtiled.iconem.com/3dtiles-tools/tileset.json?tool=upgrade&url=" + quote(url, safe="")


_UPGRADE_NOTE = ("Its b3dm hold glTF 1.0, which cesium-native does not read: 3dtiled upgrades each tile to glTF "
                 "2.0 on the fly (nothing is cached on the server), so a city view takes 6 to 13 s to fill from an "
                 "empty cache. ")

BUILTIN_TILESETS = (
    # one public tileset of each kind, each under a licence that allows reuse with attribution: no key, no token
    {"name": "Brandenburg photomeshes (25 towns)", "kind": "TILESET",
     "url": "https://isk.geobasis-bb.de/geodienste/lgb/3d_sentinel/3dmeshes/tileset.json", "group": _DEMO,
     "content": "MESH",
     "notes": "City photomeshes, textured, of 25 towns of Brandenburg, Germany, as one tileset of tilesets. "
              "From far away nothing shows (the root tiles are empty parents): set the origin on a town, e.g. "
              "Blankenfelde-Mahlow (Search for a Place, or Enter Coordinates 52.3334, 13.4271). "
              "Datenlizenz Deutschland, Namensnennung 2.0, credit: GeoBasis-DE/LGB, dl-de/by-2-0. "
              "https://www.govdata.de/dl-de/by-2-0"},
    {"name": "Helsinki photomesh 2024", "kind": "TILESET",
     "url": "https://kartta.hel.fi/3d/mesh/Helsinki_2024/tileset.json", "group": _DEMO, "content": "MESH",
     "notes": "City photomesh, textured. CC BY 4.0, credit: City of Helsinki. https://hel.fi/3d"},
    {"name": "Lyon photomesh 2023 (Grand Lyon)", "kind": "TILESET",
     "url": _upgraded("https://data.grandlyon.com/files/grandlyon/2023/mesh/tileset.json"), "group": _DEMO,
     "content": "MESH",
     "notes": "City photomesh, textured, of the whole Métropole de Lyon, France, from summer 2023 aerial images "
              "(5.5 cm pixels). " + _UPGRADE_NOTE + "Set the origin in the city, e.g. "
              "Place Bellecour (Search for a Place, or Enter Coordinates 45.7578, 4.8320). "
              "Licence Ouverte / Etalab 2.0, credit: Métropole de Lyon. "
              "https://www.data.gouv.fr/datasets/photomaillage-3d-de-la-metropole-de-lyon"},
    {"name": "Luxembourg photomesh 2020", "kind": "TILESET",
     "url": _upgraded("https://acts3.geoportail.lu/3d-data/3d-tiles/mesh3D/mesh3D_2020_v2/Cesium/tileset.json"),
     "group": _DEMO, "content": "MESH",
     "notes": "National photomesh, textured, of the Grand Duchy of Luxembourg from 2020 aerial images. "
              + _UPGRADE_NOTE + "Set the origin on a town, e.g. Place Guillaume II in "
              "Luxembourg City "
              "(Search for a Place, or Enter Coordinates 49.6116, 6.1319). CC0 1.0, credit: "
              "Administration du cadastre et de la topographie "
              "(ACT). https://data.public.lu/fr/datasets/maquette-3d-du-grand-duche-de-luxembourg/"},
    {"name": "Lille photomesh 2020 (MEL)", "kind": "TILESET",
     "url": "https://webimaging.lillemetropole.fr/externe/maillage/2020_mel_5cm/tileset.json", "group": _DEMO,
     "content": "MESH",
     "notes": "City photomesh, textured, of the Métropole Européenne de Lille, France, from spring 2020 aerial "
              "images (5 cm pixels). Set the origin in the city, e.g. the Grand-Place "
              "(Search for a Place, or Enter Coordinates 50.6372, 3.0633). "
              "Licence Ouverte / Etalab 2.0, credit: Métropole Européenne de Lille. "
              "https://www.data.gouv.fr/datasets/maquette-3d-2020-mel-1"},
    {"name": "Lille photomesh 2016 (MEL)", "kind": "TILESET",
     "url": _upgraded("https://webimaging.lillemetropole.fr/externe/maillage/2016_mel_10cm/3dtiles/tileset.json"),
     "group": _DEMO, "content": "MESH",
     "notes": "City photomesh, textured, of the Métropole Européenne de Lille, France, from 2016 aerial images "
              "(10 cm pixels). " + _UPGRADE_NOTE + "Set the origin in the city, e.g. the "
              "Grand-Place "
              "(Search for a Place, or Enter Coordinates 50.6372, 3.0633). "
              "Licence Ouverte / Etalab 2.0, credit: Métropole Européenne de Lille. "
              "https://www.data.gouv.fr/datasets/maquette-3d-mel-2016-1"},
    {"name": "Spain urban cores, PNOA 3D (IGN)", "kind": "TILESET",
     "url": "https://servicios3d.idee.es/pnoa-ma/json/tileset.json", "group": _DEMO, "content": "MESH",
     "notes": "Large-area textured mesh: the true orthophoto in 3D of Spain's urban cores. From far away nothing "
              "shows (the root tiles are empty parents): set the origin on a town, e.g. Almería "
              "(Search for a Place, or Enter Coordinates 36.8388, -2.4611). CC BY 4.0, "
              "credit: CC-BY 4.0 ign.es. https://www.ign.es/web/politica-datos"},
    {"name": "3D BAG buildings LoD2.2, Netherlands", "kind": "TILESET",
     "url": "https://data.3dbag.nl/v20250903/cesium3dtiles/lod22/tileset.json", "group": _DEMO, "content": "MESH",
     "notes": "3D buildings, untextured, with per-building attributes, every building of the "
              "country. CC BY 4.0, credit: 3DBAG by the 3D geoinformation research group (TU Delft) and "
              "3DGI. https://docs.3dbag.nl/en/copyright/"},
    {"name": "Dublin city LiDAR 2015 (COPC)", "kind": "TILESET",
     "url": _STREAM + "?format=copc&crs=EPSG:29902&url=https%3A%2F%2Fopen-lidar-data.s3.eu-central-1.amazonaws.com"
                      "%2Fdata%2FIE%2FNYU_EDU%2FDublin_City_2015%2Foverview%2Foverview.copc.laz",
     "group": _DEMO, "content": "POINTS",
     "notes": "Aerial LiDAR point cloud: a COPC file streamed as 3D Tiles (implicit octree) by 3dtiled. The file "
              "carries no CRS; it is in the Irish Grid, which &crs=EPSG:29902 tells the server. CC BY 4.0, credit: "
              "NYU, Dublin City 2015 (Laefer et al.). https://creativecommons.org/licenses/by/4.0/"},
    {"name": "Tokyo Chiyoda colour point cloud", "kind": "TILESET",
     "url": "https://3dtiled.iconem.com/proxy?url=https%3A%2F%2Ftokyodt-open-catalog-bucket.s3.ap-northeast-1."
            "amazonaws.com%2Fpoint-cloud%2Fpoint-cloud-dsm-2024%2F13101_chiyoda-ku%2Ftileset.json",
     "group": _DEMO, "content": "POINTS",
     "notes": "Colour aerial LiDAR point cloud of Chiyoda ward, central Tokyo (the Imperial Palace, Tokyo Station), "
              "pnts with Draco. The bucket answers only the Tokyo viewer, so it goes through 3dtiled's /proxy. "
              "CC BY 4.0, credit: Tokyo Metropolitan Government (Tokyo Digital Twin, ward point clouds 2024). "
              "https://www.geospatial.jp/ckan/dataset/tokyopc-23ku-2024"},
    {"name": "Tower Gaussian splats (Cesium sample)", "kind": "TILESET",
     "url": _CESIUM + "Specs/Data/Cesium3DTiles/GaussianSplats/tower/tileset.json", "group": _DEMO,
     "content": "SPLATS",
     "notes": "Gaussian splats, KHR_gaussian_splatting with SPZ, one tile of 287,000 splats. Apache-2.0, "
              "credit: CesiumJS contributors. https://github.com/CesiumGS/cesium/blob/main/LICENSE.md"},
    {"name": "Instanced boxes, i3dm (Cesium sample)", "kind": "TILESET",
     "url": _CESIUM + "Apps/SampleData/Cesium3DTiles/Instanced/InstancedOrientation/tileset.json", "group": _DEMO,
     "content": "MESH",
     "notes": "Instanced tileset: i3dm, one box drawn 25 times with its own orientation. Apache-2.0, credit: "
              "CesiumJS contributors. https://github.com/CesiumGS/cesium/blob/main/LICENSE.md"},
    {"name": "GeoTOP Amsterdam voxels", "kind": "TILESET",
     "url": "https://bedrock.engineer/geotop-voxels/geotop_amsterdam/tileset.json", "group": _DEMO,
     "content": "VOXELS",
     "notes": "Voxel tileset (3DTILES_content_voxels, implicit octree): lithology classes of the Dutch geological "
              "model under Amsterdam, built by Bedrock. GeoTOP is CC0 1.0 (BRO, TNO Geological Survey of the "
              "Netherlands). https://data.overheid.nl/dataset/36979-bro-geotop--gtm-"},
    {"name": "Google Photorealistic 3D Tiles (your key)", "kind": "TILESET",
     "url": "https://tile.googleapis.com/v1/3dtiles/root.json?key=" + API_KEY_PLACEHOLDER, "group": _DEMO,
     "content": "MESH",
     "notes": "Google's photorealistic mesh of the world. Needs your own Map Tiles API key (Google "
              "Cloud console, Map Tiles API enabled): set it in Preferences > Tokens and Keys, or "
              "replace YOUR_API_KEY in the URL with it. Not open data: Google's terms apply, "
              "including the on-screen attribution. https://developers.google.com/maps/documentation/tile/policies"},
    {"name": "3dtiled open data, city meshes", "kind": "AGGREGATE", "url": "opendata",
     "agg_params": "nest=geodetic", "group": "3dtiled aggregate sets", "content": "MESH",
     "notes": "Public photogrammetry meshes of cities on four continents, as one tileset of tilesets"},
    {"name": "3dtiled open data, everything", "kind": "AGGREGATE", "url": "open",
     "agg_params": "nest=geodetic", "group": "3dtiled aggregate sets",
     "notes": "Every open dataset the server lists: city and national photomeshes, 3D buildings, national LiDAR "
              "point clouds, heritage scans, splats"},
    {"name": "3dtiled open data, scans up to 20 km wide", "kind": "AGGREGATE", "url": "open",
     "agg_params": "nest=geodetic&max_km=20", "group": "3dtiled aggregate sets",
     "notes": "The open datasets up to 20 km wide: sites, monuments and city centres, without the national LiDAR"},
    {"name": "3dtiled photomeshes worldwide, under 50 km", "kind": "AGGREGATE", "url": "photomeshes-world-small",
     "agg_params": "nest=geodetic", "group": "3dtiled aggregate sets", "content": "MESH",
     "notes": "Textured reality meshes of sites and cities worldwide, each under 50 km on its longer side, from "
              "ArcGIS Online, city portals and national servers; most are I3S layers the server streams as "
              "3D Tiles. A mesh whose size the server does not know is here too. Many are not declared open "
              "data: check a dataset's licence before using it"},
    {"name": "3dtiled photomeshes worldwide, 50 km and wider", "kind": "AGGREGATE", "url": "photomeshes-world-large",
     "agg_params": "nest=geodetic", "group": "3dtiled aggregate sets", "content": "MESH",
     "notes": "The textured reality meshes worldwide that are 50 km or more on their longer side: regions and "
              "whole countries, the other half of the set above. Most are I3S layers the server streams as "
              "3D Tiles. Many are not declared open data: check a dataset's licence before using it"},
    {"name": "3dtiled photomeshes worldwide, 3D Tiles only", "kind": "AGGREGATE", "url": "photomeshes-world",
     "agg_params": "nest=geodetic&direct=1", "group": "3dtiled aggregate sets", "content": "MESH",
     "notes": "The textured reality meshes worldwide, of every size, that are 3D Tiles, each streamed from its "
              "producer's own server: the 3dtiled server gives the list of datasets only, and no tileset or tile "
              "passes through it. Left out: the other formats, the old tilesets with glTF 1.0 tiles, the hosts that "
              "want a key, and the tilesets the server found malformed, which only stream well through its "
              "repair. Many are not declared open data: check a dataset's licence before using it"},
    {"name": "3dtiled national and city photomeshes", "kind": "AGGREGATE", "url": "cities",
     "agg_params": "nest=geodetic", "group": "3dtiled aggregate sets", "content": "MESH",
     "notes": "Textured reality meshes published by their agencies as 3D Tiles or I3S, in Europe, Hong Kong, "
              "Australia and New Zealand: Spain's urban cores, Brandenburg, North Rhine-Westphalia, Vienna, Helsinki, "
              "Rotterdam, Lyon, Prague"},
    {"name": "3dtiled restricted meshes", "kind": "AGGREGATE", "url": "restricted-meshes",
     "agg_params": "nest=geodetic", "group": "3dtiled aggregate sets", "content": "MESH",
     "notes": "I3S city meshes that stream publicly but whose licence limits use (Queensland, Mesa, Nottingham, "
              "Fullerton): check a dataset's licence before using it. Not in the open set"},
    {"name": "3dtiled Gaussian splats worldwide", "kind": "AGGREGATE", "url": "splats-world",
     "agg_params": "nest=geodetic", "group": "3dtiled aggregate sets", "content": "SPLATS",
     "notes": "3D Tiles splat services from ArcGIS Online (KHR_gaussian_splatting with SPZ), mostly ArcGIS Reality "
              "Studio builds: Stuttgart, Phoenix, Milano, Zurich, Boston. Not declared open data: check a "
              "dataset's licence before using it"},
    {"name": "3dtiled Japan colour point clouds", "kind": "AGGREGATE", "url": "japan-pointclouds",
     "agg_params": "nest=geodetic", "group": "3dtiled aggregate sets", "content": "POINTS",
     "notes": "Colour aerial point clouds of Tokyo, Shizuoka and the Noto peninsula as 3D Tiles (CC BY 4.0), from "
              "the Tokyo Digital Twin catalogue"},
    {"name": "3dtiled point clouds worldwide", "kind": "AGGREGATE", "url": "pointclouds-world",
     "agg_params": "nest=geodetic", "group": "3dtiled aggregate sets", "content": "POINTS",
     "notes": "Point clouds worldwide, most of them I3S layers from ArcGIS Online (FEMA, Puerto Rico, Poland, "
              "Spain, New Zealand), streamed as 3D Tiles. Part of the open set, but most licences are not stated: "
              "check a dataset's licence before using it"},
    {"name": "3dtiled Open Heritage 3D scans (local frames)", "kind": "AGGREGATE", "url": "openheritage3d",
     "agg_params": "nest=geodetic", "group": "3dtiled aggregate sets", "content": "POINTS",
     "notes": "Not georeferenced: every scan is in a local frame, so use each on its own. The server places each one "
              "near its site from the archive's coordinates, at height 0, but it does not line up with imagery, "
              "terrain or other tilesets. Heritage scans from Open Heritage 3D as Potree point clouds: monuments "
              "and archaeological sites worldwide. Licences vary by dataset: check each one. "
              "https://openheritage3d.org"},
    {"name": "3dtiled heritage sites, meshes", "kind": "AGGREGATE", "url": "heritage-meshes",
     "agg_params": "nest=geodetic", "group": "3dtiled aggregate sets", "content": "MESH",
     "notes": "Georeferenced reality meshes of monuments and archaeological sites, with a few point clouds: Giza, "
              "Palmyra, Pompeii, Rapa Nui, Segovia, Kyoto from air photos of 1946 to 2020. Most are I3S layers "
              "from ArcGIS Online that the server streams as 3D Tiles. Most licences are not stated: check a "
              "dataset's licence before using it"},
    {"name": "3dtiled Iconem public projects", "kind": "AGGREGATE", "url": "iconem-public",
     "agg_params": "nest=geodetic", "group": "3dtiled aggregate sets",
     "notes": "Heritage sites scanned by Iconem, from the projects that are public on app.iconem.com: Leptis "
              "Magna, Kerma and Meroe in Sudan, Iraqi Kurdistan, Armenian monasteries, Amphipolis, the Umayyad "
              "Mosque of Damascus, Palmyra, Carthage, the Sacre-Coeur in Paris. Most are Potree point clouds the "
              "server streams as 3D Tiles, with a few meshes. Copyright Iconem: ask before any use beyond "
              "viewing. https://app.iconem.com"},
    {"name": "3dtiled vendor demo meshes", "kind": "AGGREGATE", "url": "vendor-meshes",
     "agg_params": "nest=geodetic", "group": "3dtiled aggregate sets", "content": "MESH",
     "notes": "Reality meshes published as demos by vendors (Skyline, Maxar and others), as 3D Tiles or I3S. "
              "Not declared open data and not in the open set: check a dataset's licence before using it"},
)
BUILTIN_PATH = "Built in"

CONTENT_WORDS = (("VOXELS", ("voxel",)),
                 ("SPLATS", ("splat", "3dgs", "spz")),
                 ("POINTS", ("point cloud", "pointcloud", "lidar", "copc", "pnts")),
                 ("MESH", ("mesh", "b3dm", "photorealistic")))


def content_type(entry: dict) -> str:
    """MESH, POINTS, SPLATS or VOXELS, "" when the entry doesn't tell."""
    if entry.get("content"):
        return entry["content"]
    text = f"{entry.get('group', '')} {entry.get('name', '')} {entry.get('notes', '')}".lower()
    return next((kind for kind, words in CONTENT_WORDS if any(w in text for w in words)), "")


def matches(entry: dict, query: str, kinds=()) -> bool:
    """Does the entry hold every word of ``query``, and is it of one of ``kinds``
    (none: any type)? ``AGGREGATE`` among the kinds stands for the tilesets of tilesets, whatever they hold."""
    if kinds and content_type(entry) not in kinds and not ("AGGREGATE" in kinds and entry.get("kind") == "AGGREGATE"):
        return False
    text = f"{entry.get('group', '')} {entry.get('name', '')} {entry.get('notes', '')}".lower()
    return all(w in text for w in query.lower().split())


def split_paths(s: str) -> list:
    return [p.strip().strip('"') for p in (s or "").split(";") if p.strip()]


def read(path: str) -> list:
    """Entries of one library file ([] when missing or empty)."""
    if not os.path.isfile(path):
        return []
    with open(path, "r", encoding="utf-8") as fh:
        txt = fh.read().strip()
    if not txt:
        return []
    data = json.loads(txt)
    entries = data.get("tilesets", []) if isinstance(data, dict) else data
    return [e for e in entries if isinstance(e, dict) and e.get("name")]


def read_overlays(path: str) -> list:
    """Raster overlay presets of one library file."""
    if not os.path.isfile(path):
        return []
    with open(path, "r", encoding="utf-8") as fh:
        txt = fh.read().strip()
    data = json.loads(txt) if txt else {}
    entries = data.get("overlays", []) if isinstance(data, dict) else []
    return [e for e in entries if isinstance(e, dict) and e.get("name")]


def overlay_presets(paths) -> list:
    """The key-less presets, then those of every library (unreadable files skipped)."""
    out = [dict(e) for e in BUILTIN_OVERLAYS]
    for p in paths:
        try:
            out.extend(read_overlays(p))
        except (OSError, ValueError):
            pass
    return out


def apply_overlay(ov, entry: dict) -> None:
    for f in OVERLAY_FIELDS:
        if f in entry:
            setattr(ov, f, entry[f])
    classes = getattr(ov, "scatter_classes", None)
    if classes is not None:                 # the classes before the flag: ticking Scatter adds a default class
        rows = entry.get("scatter_classes")
        if rows is None and any(k in entry for k in _OLD_SCATTER):
            rows = [{new: entry[old] for old, new in _OLD_SCATTER.items() if old in entry}]
        classes.clear()
        for row in rows or ():
            c = classes.add()
            for f in SCATTER_CLASS_FIELDS:
                if f in row:
                    setattr(c, f, row[f])
    if "scatter" in entry:
        ov.scatter = bool(entry["scatter"])


def old_overlay_detail(entry: dict):
    """Entries saved when each overlay had its own Raster detail px: the finest of those (the tileset now has
    one), or None."""
    vals = [float(o["detail_px"]) for o in entry.get("overlays", []) if isinstance(o, dict) and "detail_px" in o]
    return min(vals) if vals else None


def read_all(paths) -> list:
    """[(path, entry)] over every library; unreadable files are reported as
    (path, {"error": ...})."""
    out = []
    for p in paths:
        try:
            out.extend((p, e) for e in read(p))
        except (OSError, ValueError) as exc:
            out.append((p, {"error": str(exc)}))
    return out


def builtin_rows() -> list:
    """The public entries every install offers, as read_all() rows."""
    return [(BUILTIN_PATH, dict(e)) for e in BUILTIN_TILESETS]


LABEL_GROUP_MIN = 12        # a picker row clips its group to no fewer characters than this


def clip_label(group: str, name: str, count: str = "", room: int = 74) -> str:
    """A picker row: ``group / (count) name`` in ``room`` characters. ``count`` is never clipped; the group
    loses its end first (down to LABEL_GROUP_MIN characters), then the name its middle."""
    room -= len(count)
    if group and len(group) + 3 + len(name) > room:
        keep = max(LABEL_GROUP_MIN, room - 3 - len(name))
        if keep < len(group):
            group = group[:keep - 1].rstrip() + "…"
    head = f"{group} / " if group else ""
    room -= len(head)
    if len(name) > room:
        cut = (room - 1) * 2 // 3
        name = name[:cut].rstrip() + "…" + name[-(room - 1 - cut):].lstrip()
    return head + count + name


def entry_from_item(item) -> dict:
    e = {f: getattr(item, f) for f in ITEM_FIELDS if hasattr(item, f)}
    def plain(v):                           # colours are bpy arrays: lists for JSON
        return v if isinstance(v, (str, int, float, bool)) or v is None else [float(x) for x in v]
    e["overlays"] = []
    for o in getattr(item, "overlays", []):
        oe = {f: plain(getattr(o, f)) for f in OVERLAY_FIELDS if hasattr(o, f)}
        if hasattr(o, "scatter"):
            oe["scatter"] = bool(o.scatter)
            oe["scatter_classes"] = [{f: plain(getattr(c, f)) for f in SCATTER_CLASS_FIELDS}
                                     for c in o.scatter_classes]
        e["overlays"].append(oe)
    if getattr(item, "notes", ""):          # none: save_entry keeps the library's own
        e["notes"] = item.notes
    return e


def placeholder_error(url: str) -> str:
    """The message Start reports for a URL that still holds the API key placeholder, else ""."""
    if API_KEY_PLACEHOLDER in (url or ""):
        return "No Google key: Preferences > Tokens and Keys"
    return ""


def apply_entry(item, entry: dict, add_overlay=None) -> None:
    """Fill a TilesetItem from an entry. ``add_overlay(item)`` returns a new
    OverlayItem (bpy collections need ``item.overlays.add()``)."""
    for f in ITEM_FIELDS:
        if f in entry:
            setattr(item, f, entry[f])
    if hasattr(item, "notes"):              # the panel shows them: the licence and credit stay in sight
        item.notes = str(entry.get("notes") or "")
    if "overlay_detail_px" not in entry and old_overlay_detail(entry) is not None:
        item.overlay_detail_px = old_overlay_detail(entry)
    if add_overlay is None:
        return
    for oe in entry.get("overlays", []):
        apply_overlay(add_overlay(item), oe)


def save_entry(path: str, entry: dict) -> bool:
    """Insert or replace (by name) an entry. Re-reads the file just before
    writing and replaces it atomically, so teammates editing the same NAS
    file lose at most a concurrent edit of the same entry. True = replaced."""
    entries = read(path) if os.path.isfile(path) else []
    other = {}                       # overlay presets and whatever else the file holds
    if entries:
        with open(path, "r", encoding="utf-8") as fh:
            data = json.load(fh)
        if isinstance(data, dict):
            other = {k: v for k, v in data.items() if k not in ("version", "tilesets")}
    replaced = False
    for i, e in enumerate(entries):
        if e.get("name") == entry["name"]:
            keep = {k: e[k] for k in ("group", "notes", "content") if k in e and k not in entry}
            entries[i] = {**entry, **keep}
            replaced = True
            break
    else:
        entries.append(entry)
    d = os.path.dirname(os.path.abspath(path))
    os.makedirs(d, exist_ok=True)
    fd, tmp = tempfile.mkstemp(prefix=".tilesets-", suffix=".json", dir=d)
    with os.fdopen(fd, "w", encoding="utf-8") as fh:
        json.dump({"version": VERSION, "tilesets": entries, **other}, fh, indent=2,
                  ensure_ascii=False)
        fh.write("\n")
    os.replace(tmp, path)
    return replaced
