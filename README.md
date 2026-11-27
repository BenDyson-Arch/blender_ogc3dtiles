# OGC 3D Tiles Streaming — Blender Plugin

> **Experimental fork.** This is a speed, UI and scene georeference rework of
> [jo-chemla/blender_ogc3dtiles](https://github.com/jo-chemla/blender_ogc3dtiles), offered back upstream
> (see [issue #6](https://github.com/jo-chemla/blender_ogc3dtiles/issues/6)). It branched from upstream
> `10d713d` and is being merged with the latest main. It keeps the same extension id, so it replaces the
> upstream add-on when installed: uninstall one before installing the other. Only the cesium-native
> backend was worked on. Use upstream for anything you rely on.

**Documentation and slides**: [blender-3dtiles.iconem.com](https://blender-3dtiles.iconem.com/) ·
**[Releases](../../releases)**

Made by [Jonathan Chemla](https://github.com/jo-chemla), CTO of [Iconem](https://iconem.com/).

## Features

- **Content:** cesium-native brings for free all supported flavors of
  [3D Tiles](https://github.com/CesiumGS/3d-tiles)
  ([1.0](https://docs.ogc.org/cs/18-053r2/18-053r2.html) /
  [1.1](https://docs.ogc.org/cs/22-025r4/22-025r4.html)) and tile content:
  - Tiled meshes: b3dm, glb,
    [Draco](https://github.com/KhronosGroup/glTF/tree/main/extensions/2.0/Khronos/KHR_draco_mesh_compression),
    [meshopt](https://github.com/KhronosGroup/glTF/tree/main/extensions/2.0/Vendor/EXT_meshopt_compression),
    [KTX2](https://github.com/KhronosGroup/glTF/tree/main/extensions/2.0/Khronos/KHR_texture_basisu)
  - Tiled point clouds: `pnts`, glTF points
  - Tiled 3DGS splats:
    [`KHR_gaussian_splatting`](https://github.com/KhronosGroup/glTF/tree/main/extensions/2.0/Khronos/KHR_gaussian_splatting),
    SPZ or uncompressed, as native
    [Blender 5.3](https://developer.blender.org/docs/release_notes/5.3/rendering/) splats
  - Sources: [Google Photorealistic 3D Tiles](https://developers.google.com/maps/documentation/tile/3d-tiles),
    [Cesium ion](https://cesium.com/platform/cesium-ion/) assets, a WGS84 globe
- **Shared node groups:** material shader, geometry, metadata (colour by class or number,
  class opacity) and compositor. One graph applies to every tile, whether already loaded
  or streamed later
- **Rendering:** EEVEE and Cycles, plus a "converged animation" render that waits for the
  tiles of each frame to finish loading before rendering it
- **Raster overlays** draped on tiles: URL template, TMS, WMTS, WMS, ion, Bing, Google,
  Azure, again feature-parity with all formats cesium maintains support for.
- **Clipping:** cut a tileset with Blender objects, either as clip-polygons or as 3D
  boxes, useful to combine overlapping tilesets like focus high-res drone scan into a
  coarser, larger extent, city-wide scan. It works on meshes, point clouds and splats,
  follows live as you move the objects, and can be keyframed for renders. Geometry-level
  clipping in cesium-native is requested in
  [#1486](https://github.com/CesiumGS/cesium-native/issues/1486).
- **Several tilesets at once,** placed around a scene origin usually auto-set at tileset
  centroid, or that you can set by searching for a place name; local and network-share
  tilesets, shared libraries of tilesets, and copying a tileset into the project,
  cropped to an area
- **Libraries and local files:** tileset libraries, the disk cache, copying a tileset
  into the project

[cesium-native](https://github.com/CesiumGS/cesium-native) does the tile selection,
loading and decoding through the [cesium-native-python](https://github.com/calebbuffa/cesium-native-python)
bindings + some niceties like raster overlays or clips. Tiles load and unload around
the viewport camera, or around the render camera for animations. Different approach
than the pure-Python [CesiumForBlender](https://github.com/CognitoBit/CesiumForBlender)
([forum post](https://community.cesium.com/t/cesium-for-blender/46938))
although I keep a python native fallback.

![Google Photorealistic 3D Tiles over the Colosseum in Blender: viewport with the add-on sidebar, then EEVEE, Cycles with a 10 kW lamp, and EEVEE through the beauty compositor (EDL 16)](docs/img/rome_google_3dtiles.jpg)

![Sidebar in three columns: Location and Tilesets - Appearance with Shading, Points, Color by Data, Compositor Look, Geometry Graph and Globe Navigation - Location's Change… on a BlenderGIS scene, and Render & Export](docs/img/sidebar.jpg)

## Installation

The add-on is a Blender extension, for Blender 4.2 or newer (Gaussian splats need 5.3).

1. In Blender: Preferences, Get Extensions, the drop-down arrow, *Repositories*, **+**, *Add Remote
   Repository*, with this URL and *Check for Updates on Startup* ticked:
   `https://github.com/Iconem/blender_ogc3dtiles/releases/latest/download/index.json`
2. Still in Get Extensions, search *OGC 3D Tiles* and press Install. Blender then offers each new
   version there. Without a repository: download `ogc_3dtiles_streaming-<version>.zip` from the
   [Releases](../../releases) page and use *Install from Disk* in the same drop-down.
3. For the cesium-native backend (faster; raster overlays, point clouds, splats, voxels,
   Cesium ion, the globe and terrain need it): open the add-on preferences and press **Install wheel from GitHub
   Release**, then restart Blender. No compiler is needed. Without it, the pure Python
   backend streams mesh tilesets.

The documentation's *Installation* page has more: installing from a terminal, building the zip
from a checkout, where the wheels come from.

## Quick start

1. Open the sidebar of the 3D viewport (N), tab **3D Tiles**.
2. Add a tileset entry (+) and paste a `tileset.json` URL: a Cesium ion asset, Google
   Photorealistic 3D Tiles, a local file, a share link.
3. For Cesium ion or Google, paste your token or API key once in the add-on preferences, *Tokens and
   Services*: every tileset uses it, and it stays out of your .blend files.
4. Leave *Location* as it is: the first tileset centres the scene, or the scene's own georeference (BlenderGIS, GeoTools) places it.
5. Press **Start** and navigate: tiles load as the camera moves.

The tab has four panels: **Location** (where it is), **Tilesets** (what you stream), **Appearance** (how it
looks) and **Render & Export** (what you take away).

## Development

```text
PYTHONPATH=src python -m pytest -q
ruff check --select E9,F src/blender_ogc3dtiles tests scripts
blender --command extension build --source-dir src/blender_ogc3dtiles --output-dir dist
```

Setup, tests and releasing, the architecture, the cesium-native wheel and versions, and the roadmap
are in the documentation, under *Development*. Its pages live in [`site/`](site), the slide decks in
[`slides/`](slides); both are built and deployed by
[`.github/workflows/docs.yml`](.github/workflows/docs.yml).

## License

[MIT](LICENSE).
