---
title: "cesium-native: wheel and versions"
description: "Building the wheel, versions and upgrade notes"
---

## Building the wheel

The add-on installs pre-built wheels (see
[Installing the native backend](/guide/installation)).  The build
fixes for Windows, manylinux and macOS
([cesium-native-python#3](https://github.com/calebbuffa/cesium-native-python/pull/3),
October 2026) and the cibuildwheel workflow that builds wheels for the three
OSes and CPython 3.11 to 3.13
([#4](https://github.com/calebbuffa/cesium-native-python/pull/4), merged
5 November 2026) are both upstream, so `pip install .` works from a plain
checkout and a `v*` tag there builds and publishes wheels.  Upstream has not
tagged a release yet, so the add-on still installs from the jo-chemla fork's
release; once a release exists on the upstream repository, the
*Wheel release repo* preference can point there.  The add-on no longer
carries a patch or a wheel workflow of its own.

## What vcpkg is, and why the wheel takes hours to build the first time

[vcpkg](https://vcpkg.io) is Microsoft's C/C++ package manager: a recipe
("port") per library that downloads its sources and builds them for the
target platform and compiler.  cesium-native declares its dependencies in a
`vcpkg.json` and pulls them through vcpkg (via its `ezvcpkg` CMake wrapper):
thirty direct dependencies (Draco, meshoptimizer, KTX, libjpeg-turbo,
libwebp, zlib-ng, zstd, OpenSSL, curl, sqlite3, s2geometry, tinyxml2,
blend2d, glm, spz, ...) plus their own, such as abseil for s2geometry.  They are compiled from source, which is why a cold
wheel build takes one to three hours per OS, and why the CI caches the
built vcpkg tree (later builds only compile the bindings, about 15 minutes).
vcpkg pins all libraries together through a *baseline* (a commit of the
vcpkg ports registry): moving the baseline upgrades every dependency at once,
which is what makes some cesium-native upgrades expensive for the binding.

## Vendored version vs upstream

The Python binding vendors cesium-native as a git submodule.

| | version | date |
|---|---|---|
| vendored by cesium-native-python (`extern/cesium-native`) | v0.59.0 | 2026-03-31 |
| latest cesium-native release at the time of writing (2026-11-13) | v0.66.0 | 2026-11 |

Already in v0.59.0 and used by the add-on: `KHR_gaussian_splatting` with SPZ
decoding (v0.56.0, release-candidate classes in v0.58.0), raster overlays
(TMS / WMTS / WMS / URL template / ion / Bing / Google / Azure), the
ellipsoid tileset loader, Draco / meshopt / KTX2 decoding, quantized-mesh
terrain, implicit tiling.

| release | for the add-on | upstream changes |
|---|---|---|
| v0.60.0 (2026-05) | — | `MAXAR_content_geojson` (Maxar vendor extension: GeoJSON files as tile content, with a properties schema), `BoundingRegionBuilder::expandToIncludeBoundingRegion`, GeoJSON overlay style fix. |
| v0.61.0 (2026-06) | vector overlays | `VectorTilesRasterOverlay` (a 3D Tiles vector tileset rasterised with a style and draped like imagery), overlays draw points, `3DTILES_content_conditional`, `EXT_mesh_primitive_edge_visibility`, MAXAR feature ids. Breaking: `GeoJsonDocumentRasterOverlay` moved to `CesiumVectorOverlays`. |
| v0.62.0 (2026-07) | **binding work** | Breaking: vcpkg baseline upgrade, image types moved to a new `CesiumImage` library, position / normal / accessor APIs changed (variant types, `normalized` argument). Adds accessor visitors (position, normal, quaternion, colour), primitive-mode retopologising, `KHR_billboard`, `KHR_mesh_quantization` texcoord types, GeoJSON properties as structural metadata. |
| v0.63.0 (2026-08) | — | `KHR_lights_punctual`, Bentley line / point style materials, GeoJSON point rasterising fix, MAXAR string offsets fix. |
| v0.64.0 (2026-09) | general culling volumes | `ViewState` accepts general culling volumes (not only a perspective frustum), intersection tests on `BoundingVolume`, area paging for fixed-LOD terrain regions. |
| v0.65.0 (2026-10) | robustness | Breaking: `ViewState` takes a delegate computing the tile screen-space error (replaces the fixed geometric-error setter). Fixes: Draco out-of-bounds read, PNTS section length check. `GS_3DT` iTwin reality data, styling provider for `VectorTilesRasterOverlay`. |
| v0.66.0 (2026-11) | security fix | Integer overflow / out-of-bounds write when decoding `EXT_meshopt_compression`; experimental glTF 2.1 and 3D Tiles 2.0; `CESIUM_DISABLE_SPZ` build option; `KHR_implicit_shapes` classes renamed. |

Reading: the meshopt fix is a reason to bump even without new features;
v0.62 is the release that makes the bump expensive (vcpkg baseline, image
and accessor API changes touch most of the binding); v0.64 / v0.65 are the
ones the add-on would use first.  Source:
[cesium-native CHANGES.md](https://github.com/CesiumGS/cesium-native/blob/main/CHANGES.md).

### After the bump: what to recheck in the add-on

The binding plans the bump in two steps, v0.61 then v0.66
([issue 8](https://github.com/calebbuffa/cesium-native-python/issues/8)). Once a wheel
with v0.66 exists, check which add-on workarounds cesium-native makes unnecessary,
and what it unblocks:

- **Workarounds to retest**, all in `tileset/asset_fixes.py`: `data:` URIs, subtree
  JSON without `byteLength`, and content-less tiles whose error is below their
  parent's (rendered as holes).
- **Unblocked**: tiles with several `contents` (load nothing on v0.59, so they give
  no metadata either), `VEC3` metadata table columns (raise in the binding today),
  a `GltfModifier` combined with raster overlays (cesium-native#1307), and 3D Tiles
  2.0 (`*.tileset.gltf`, see the handoff notes).
- **Binding API changes to absorb**: `CesiumImage` (v0.62), accessor and position
  APIs (v0.62), the screen-space-error delegate replacing the geometric-error
  setter (v0.65).

## Non-perspective cameras (orthographic, panoramic)

Orthographic views are exact already on v0.59: the binding has had an
orthographic `ViewState(position, direction, up, viewport, left, right,
bottom, top)` since its first commit. It culls with the four side planes and
uses error = geometric error × viewport height / frame height, independent of
distance. The add-on builds it for orthographic viewports and cameras since
0.6.1 (eye on the pivot, half extents from the projection matrix).

Panoramic cameras, two ways:

- **v0.59, what the add-on does:** `update_view_group` takes several view
  states and selects for their union, so a panoramic camera becomes six 90°
  perspective views of a cube at its position (`camera.panorama_faces`).
  Each face gets the panorama's angular resolution at its centre: an
  equirectangular image W px wide over 360° gives W / 4 px per face, more when
  its height is finer per degree. Fisheye cameras drop the faces outside
  their field of view. Four faces of a tetrahedron would need square fields
  of view of about 127°, whose corners are 9 times finer than their centres
  (3 times on a cube face), so the six cube frusta, cheap to test, stay the
  better split.
- **v0.65 / v0.66, an alternative:** `ViewState(boundingVolume,
  measureDelegate)` takes a culling volume and a function computing each
  tile's error. It is meant for selecting a geographic area, so it puts its
  position at the area's centre on the ground, not at an eye. A panorama can
  still use it: a sphere around the eye does the culling, and the error
  function computes the distance from the real eye itself (an equirectangular
  error is geometric error / distance × width / 2π). Loading priority then
  follows the wrong point, and a Python error function would run once per
  visited tile, so the binding would rather offer built-in ones in C++.

A view state taking an eye position, a culling volume and an error function
is requested upstream:
[cesium-native#1501](https://github.com/CesiumGS/cesium-native/issues/1501).

## Which tiles load, and in which order

cesium-native decides both. The add-on sets a few of its `TilesetOptions` and leaves the others at
cesium-native's defaults (read from the binding, cesium-native v0.59):

| Option | cesium-native | The add-on | What it does |
|---|---|---|---|
| `maximum_screen_space_error` | 16 | 8, *Max SSE* per tileset | A tile is refined while its error on screen is above this, in pixels. |
| `maximum_simultaneous_tile_loads` | 20 | 64, *Concurrent Requests* | Tiles downloading or decoding at once. |
| `maximum_cached_bytes` | 512 MB | 512 MB, *cesium-native cache* | Tiles no longer shown are kept up to this, for a quick return to a view. |
| `main_thread_loading_time_limit` | 0, no limit | 4 to 48 ms, from *Imports / tick* and *Build ms while navigating* | Time per update for the work done on the main thread. The Blender objects are built there. |
| `forbid_holes` | false | **true** | A tile is not refined until all its children are loaded, so no gap shows while they load. |
| `preload_siblings` | true | **false** | Load the siblings of the shown tiles, out of view. Off: fewer objects built for nothing. |
| `preload_ancestors` | true | default | Load the parents of the shown tiles, so zooming out has something to show at once. |
| `loading_descendant_limit` | 20 | default | With more than this many descendants still loading under a tile, that tile is loaded and shown in the meantime. |
| `enable_frustum_culling` | true | default | Tiles outside the view are not selected. |
| `enable_fog_culling` | true | **false** | Drop far tiles hidden by distance haze. Off: it removed the far side of wide orthographic frames. |
| `enable_occlusion_culling`, `delay_refinement_for_occlusion` | true | **false** | Skip tiles hidden behind others. It needs occlusion results from the renderer, which Blender does not give. |
| `culled_screen_space_error`, `enforce_culled_screen_space_error` | 64, true | default | The coarser error for tiles kept although culled, when a culling test is off. |
| `render_tiles_under_camera` | true | default | Keep the tiles under the camera when it looks at the horizon. |
| `enable_lod_transition_period`, `lod_transition_length`, `kick_descendants_while_fading_in` | false, 1 s, true | false | Cross-fade between levels of detail. It needs a renderer that fades tiles. |
| `tile_cache_unload_time_limit` | 0, no limit | default | Time per update spent unloading tiles. |
| `content_options.ktx2_transcode_targets` | GPU formats | none | KTX2 textures are decoded to RGBA pixels, which is what Blender takes. |
| `excluders` | none | the clip objects, hidden datasets | Tiles that are never loaded. |

The **load order** is not an option. Each tile to load gets a group and a number (cesium-native v0.59:
`Tileset.cpp`, `computeTilePriority`; `TileLoadTask.h` for the sorting):

1. The group, and a group is emptied before the next is touched:
   - *Urgent*: a tile that now meets the screen-space error, whose children were shown at the last update,
     and that is not loaded. Until it loads, cesium-native keeps drawing its children: more detail than
     asked, more triangles and more objects. The common case is zooming out, or the camera moving away:
     the coarser tile that should replace the fine ones is missing, so loading it frees more than it
     costs. With `forbid_holes` on, as in the add-on, those children stay until it is there.
   - *Normal*: tiles needed for the view at its level of detail.
   - *Preload*: ancestors and siblings of the shown tiles.
2. Inside a group, the smallest `(1 - cos(angle to the view direction)) x distance` first: the centre of
   the view before its edges, near before far.

So the order is neither by depth in the tree nor by error, and the binding offers no hook to change it.

Other viewers order differently:

- **CesiumJS** mixes several factors into one number per tile: its distance, whether it sits in the
  central part of the screen (foveated screen-space error), its depth in the tree, and flags for
  progressive resolution and for preloading along a camera flight. By default shallower tiles come
  first (`preferLeaves` is off). cesium-native kept only the angle and the distance.
- **3DTilesRendererJS** lets an application replace the `priorityCallback` of its download and parse
  queues, a function comparing two tiles (its default: shallower first, in the frustum, used, higher
  error, nearer).

The same in cesium-native would be a comparison function, or a choice between a few built-in orders,
on `TilesetOptions`. An issue asking for it is drafted, to be posted on cesium-native in early December 2026.

## Requests in flight

`CurlAssetAccessor` runs each request as one blocking `curl_easy_perform` inside
`AsyncSystem.runInWorkerThread`. A request therefore holds a thread of the task processor for its whole
round trip, and those threads also decode tiles. With the default `NativeTaskProcessor()` (one thread per
core), no more requests are in flight than there are cores, whatever *Concurrent Requests* says. Ben Dyson
measured at most 16 in flight on his machine
([issue 6](https://github.com/jo-chemla/blender_ogc3dtiles/issues/6)).

The binding needs no change to lift this. Python can subclass `IAssetAccessor` and return a promise, as
`tileset/asset_fixes.py` already does. Ben's fork
([`experimental`](https://github.com/BenDyson-Arch/blender_ogc3dtiles/tree/experimental),
`asset_fixes.make_network_threads_accessor`) does the following:

- It calls the curl accessor with an `AsyncSystem` on a `NativeTaskProcessor` of its own: 64 threads, more
  when the tilesets' *Concurrent Requests* (plus 20 per raster overlay) ask, up to 512. A new pool takes the
  requests when the setting changes; the old one is shut down after its last answer.
- Two Python threads hand the answers back: they look at the pending curl futures every 5 ms
  (`Future.is_ready`, about 0.2 µs each) and resolve the tileset's promise of each one that is done. The
  binding's continuations cannot call Python, so something has to wait in Python; a thread per request did it
  first. While nothing is pending the two threads sleep.

He measured, with a 300 ms round trip: 32 requests/s on 10 threads and 165 on 64 (38 KB responses); in a
second run, 191 on 64 and 634 on 256.

It was first left out: over Rome Blender's main thread was the limit, not the requests, and 64 load threads did
not fill the view faster. Blender's side has got quicker since, and it was measured on 2 December with a local
server that answers each request after 300 ms
([Performance](/dev/performance#requests-on-threads-of-their-own)): with *Concurrent Requests* at 64 a view of a
city photomesh is complete after 16 s with Ben's accessor (64 requests in flight) against 22 s with the default
one (16 in flight), and 27 to 30 s with today's defaults. At 20 requests, or on a fast server, it changes
nothing. It is on, in `asset_fixes.make_network_threads_accessor`; `native_backend.NETWORK_THREADS = False`
puts the requests back on the task processor's threads.

A Python `ITileExcluder` pays the same lock: `update_view_group` releases the GIL and each `should_exclude` takes
it back, once per tile visited ([Performance](/dev/performance#the-box-excluder)). The *keep* modes of a clip box
avoid it with cesium-native's `RasterizedPolygonsTileExcluder` on the box footprint; the *cut* modes need the
heights and stay in Python until a box excluder exists in C++, asked for in
[CesiumGS/cesium-native#1486](https://github.com/CesiumGS/cesium-native/issues/1486) and drafted for the binding.

For the binding the class is written and built: `BoxTileExcluder` in
`csrc/CesiumNative/Tiles3dSelectionBindings.cpp`, bound next to `RasterizedPolygonsTileExcluder`, on the
`feat/box-tile-excluder` branch of the fork (a wheel from it, not in a release). It holds each box as the
3 x 4 matrix from ECEF to the box's unit cube, tests a tile's oriented bounding box on the box's three axes
(inside or outside, any box or all), and never takes the GIL. The add-on uses it when the binding has it, for
the *cut* and the *keep* modes, and keeps the excluder in Python for older wheels: over Rome a selection takes
4 ms instead of 54 to 61 in a *cut* mode, 1.3 ms instead of 3.6 to 4.0 in a *keep* mode
([Performance](/dev/performance#clip-boxes-tested-by-the-binding)).

The clean fix is in cesium-native itself: `CurlAssetAccessor` driving its transfers with `curl_multi`, a few
threads for hundreds of requests, the worker threads left to decoding. An issue asking for it is drafted, to
be posted on cesium-native with the one on the load order.

## Tiled formats cesium-native reads, and what needs a converter

cesium-native loads 3D Tiles 1.0 / 1.1 (`tileset.json`, implicit tiling,
b3dm, i3dm, pnts, cmpt, glTF / GLB with Draco, meshopt, KTX2, SPZ splats),
quantized-mesh terrain (`layer.json`), Cesium ion assets, iTwin content and
its procedural ellipsoid.  It does not read Potree, COPC / LAZ, I3S / SLPK,
Bentley 3MX, or splat streaming formats (stream-SOG, RAD, LCC, ...): those
go through a converter that serves them as 3D Tiles, ahead of time or on the
fly (a middleware such as 3dtiled).  In process, the Python binding allows
`TilesetContentLoader` subclasses (a loader written in Python that returns
glTF models per tile), so a COPC or Potree loader could live in the add-on,
bounded by Python decoding speed; the content-type registry
(`GltfConverters.register_magic` / `register_file_extension`) only maps to
the converters compiled into cesium-native.
