---
title: "LOD / Streaming"
description: "How fine the tiles are, how fast they come in, and which camera decides"
---

The **LOD / Streaming** panel, last in the sidebar, decides which view the tiles are selected for, and
shows the tile bounds and the statistics. How detailed they get is *Max SSE (live)*, under Start / Stop at
the top of the sidebar. How fast they are brought into Blender depends on the
computer more than on the scene: those settings are in the add-on preferences (*Preferences > Add-ons >
OGC 3D Tiles > Performance*, and *Cache* for the disk cache), the same for every file. The panel's
**Performance and Cache…** button opens them.

## Stream for: which camera decides

| Stream for | Tiles are selected for |
|---|---|
| **3D viewport** (default) | The view you navigate in. |
| **Scene camera** | The active scene camera, at the render resolution. |
| **Chosen camera** | A camera object you pick in the field below. |
| **Cameras of a collection** | Every camera of a collection at once, see [Several cameras at once](#several-cameras-at-once). |

With a camera selected, the viewport is free: orbit, step back, and look at what that camera pulls
in. Tiles refine inside its view and stay coarse, or are not loaded at all, outside of it. Move the
camera, or scrub the timeline when it is animated, and the tiles follow.

![Looking through the scene camera that selects the tiles, over the Capitoline Hill in Rome](/img/lod_camera_view.jpg)

![The same moment from outside: tiles exist, and are detailed, only where the camera looks](/img/lod_outside_view.jpg)

![The same idea rendered: through the scene camera, then from outside with the camera drawn large, over the tiles it selected](/img/lod_camera_render.jpg)

![From outside: the camera drawn large, over the patch of tiles it selected](/img/lod_outside_render.jpg)

- Looking through the camera (Numpad 0) shows what a render will contain.
- Looking from outside shows how far the selection reaches and where detail stops. It is the way to
  check a shot before a long render, or to understand why a view is heavy.
- To freeze what is loaded while you look around, untick the tileset's checkbox in the list. To keep it as
  plain objects, use [Freeze](/features/rendering#freeze-and-export).

## Panoramic cameras

![An equirectangular panorama in Cycles over the Colosseum, and from above with one colour per tile: tiles are selected all around the camera](/img/camera_pano.jpg)

![Top view of the panorama's tiles, one colour each](/img/camera_pano_top.jpg)

A panoramic camera (Cycles: equirectangular, fisheye, central cylindrical, cube map face) works as
*Scene camera* or *Chosen camera*. Tiles are selected all around it, as six 90° views of a cube, and
each view gets the panorama's own resolution: an equirectangular render 4096 × 2048 has 1024 px per
quarter turn, so tiles are as fine as the render needs at the horizon; a square one (1920 × 1920)
is finer vertically and gets 960 px. Fisheye cameras skip the cube faces outside their field of
view: a 180° fisheye uses five. Detail close to the camera comes in refinement steps, the finest
last: on Notre-Dame with Google tiles, two minutes for the full set, the tower tops in the last
step. Wait for the loading count to settle before rendering. EEVEE does not render panoramic cameras; Cycles
does.

## Several cameras at once

**Stream for: Cameras of a collection** selects tiles for every camera of a collection at the same
time (cameras in its child collections and hidden ones count too, up to 64), each at the render
resolution, panoramic ones all around. The tiles each camera needs load together, and none is
dropped because another camera does not see it. The small button next to the collection adds the
3D viewport to them (off by default).

- Two or more 360° panoramas: put their cameras in one collection. In a test with two
  equirectangular panoramas about 100 m apart over Sacré-Cœur, 38 tiles were shown against 28 for one of them alone.
- A camera path: **Cameras Along the Animation**, under *Stream for* (with the scene camera, a chosen
  camera or a collection), copies that camera at evenly spaced frames of the animation into an `OGC3D Path Cameras` collection and sets
  *Stream for* to it, without the viewport. The number beside the button is how many cameras (12
  by default). The detail the whole path needs is then loaded at once, ready for
  [Freeze Tiles](/features/rendering#freeze-and-export).
- cesium-native selects for the union of the views. The Pure Python backend only uses the first
  one.

## Max SSE: how fine

A tileset is a pyramid: a few coarse tiles at the top, and under each tile finer ones that replace
it. Every tile declares its **geometric error**: how far, in metres, it is from the real shape.

Seen from a distance, that error covers a number of pixels on screen: the **screen-space error**
(SSE). A tile whose error covers more pixels than **Max SSE** is replaced by its finer children; one
under it is fine enough and stays.

| Max SSE | Result |
|---|---|
| 2 to 4 | Very fine. Many more tiles, more memory, slower. |
| 8 | Finer: close-up views and stills of meshes. |
| **16** (default) | A good balance, and cesium-native's own default. |
| 32 and more | Coarse and fast: far views, heavy point clouds, slow connections. |

- The setting is *Max SSE (live)*, under Start / Stop at the top of the sidebar. It is live: change it and
  tiles are re-selected at once.
- Because it is measured in pixels, a larger window or a higher render resolution loads more.
- What a value looks like depends on the tileset and on the tool that made it, since each tool
  declares its errors its own way. Tick the checkbox next to **Tileset Max SSE** on a tileset entry to
  give it its own value instead of this one.
- To see the levels on screen, colour the tiles by *Tile*, then *Level* or *Error*, in
  [Nodes: Metadata](/features/nodes-metadata#colour-by-level-of-detail).

## Performance: how fast

In *Preferences > Add-ons > OGC 3D Tiles > Performance*, for this computer and every file. A .blend saved
by an older version keeps the values it had in its scene, unused.

- **Concurrent Requests** (20 by default, per tileset): how many tiles are requested at the same time.
  With cesium-native it counts tile loads in flight, download and decoding, and changes live; 20 is
  cesium-native's own default. With the Python backend it is the number of parallel downloads, applied
  at the next Start. Raise it on a fast connection, lower it if a server refuses requests.

What costs what, with figures, is on the [Performance](/dev/performance) page.

The next settings decide how much the viewport does at each step of the streaming
loop (an update and a redraw of the view). Renders are not affected: a converged render waits for every
tile whatever these are.

- **Imports / tick** (4 by default): how many downloaded tiles become Blender objects at each step of
  the streaming loop. Building objects happens on Blender's main thread, the one that also draws the
  interface. Higher fills the view faster but makes navigation stutter while tiles pour in; lower
  keeps the interface smooth and fills more slowly.

- **Longer steps while idle** (on by default): while nobody clicks, turns the wheel or presses a key and the
  view is at rest, a step builds tiles for as long as Blender took to update and redraw after the last ones,
  up to five times the *Imports / tick* budget. The view fills faster and updates about twice a second; a
  click, the wheel or a key brings the short steps back. Moving the mouse does not: counting it built 8 %
  fewer tiles for a wait 17 ms shorter when a click comes. Over Rome: 4,640 tiles built in two minutes instead
  of 4,031 to 4,082, and 5,091 to 5,499 with the tile pool
  ([Performance](/dev/performance#longer-steps-while-idle)).

- **Gather tiles for ms** (0 by default): with the view at rest, tiles that finish loading wait this long and
  are then built and shown together, in fewer and longer steps. Measured over Rome it builds as many tiles and
  makes a click wait longer, since a redraw costs per tile shown and not per step: leave it at 0 unless a
  scene of yours says otherwise. While the view moves, tiles are gathered for 150 ms whatever this says, which
  builds half as many tiles again
  ([Performance](/dev/performance#fewer-larger-steps)).

- **Tile materials from a template** (on by default): a textured tile starts from a copy of a finished
  material of its tileset and only takes its own image, about 3 ms less per tile. See the [Performance](/dev/performance#tile-materials-from-a-template)
  page for how a template is matched. Point tiles coloured by their own colours have templates too.

- **Decoded textures (more memory)** (off by default): JPEG textures handed to Blender as the pixels
  cesium-native already decoded, in a TIFF without compression. Blender reads one in 1.8 ms at the tile's first
  draw instead of decoding the JPEG on its main thread (6.7 ms at 1024 px), but it takes about 4 MB of memory
  instead of 0.2 MB: some 4 GB more for 1,000 tiles. It applies to tiles loaded from then on.

## Max points / vertices (beta)

In *Performance*. A ceiling, in millions, on what is shown across all tilesets. Over it, every tileset is
streamed coarser until the view fits, and LOD / Streaming shows by how much (*SSE x1.50*). Detail returns when there
is room. 0, the default, means no ceiling. The coarsest tiles of a tileset are always shown, so a
ceiling below their size cannot be met.

## Tile materials: Lighter tiles or Instant switches

In *Performance*. Blender goes through a material again each time nodes are added to it or taken
out, and *Color correction* and *Terrain blending* work through nodes in the tile materials. With a
thousand tiles loaded, ticking one of those boxes freezes the viewport for 4 to 7 s (Blender 5.3, an
RTX A1000 laptop).

- **Instant switches**, the default: every tile gets the nodes when it loads, doing nothing until a box is
  ticked. A tile takes about 3 ms longer to build (13.5 ms against 10.2 on a walk through the Iconem
  datasets over Google), so a view fills about a sixth slower: 714 tiles built per 30 s against 851.
- **Lighter tiles**: the nodes go in when a box is ticked. Tiles draw at their fastest, and ticking or
  unticking a box on many loaded tiles costs that freeze, once.

The choice applies to the tiles that load after it is made. Longest time the viewport stays without a
redraw after the edit, on Giza over Google Photorealistic 3D Tiles, on a 4K screen (1,450 to 1,700 Google
tiles shown, 2,200 to 3,000 tile materials; two runs each):

| Edit | Lighter tiles | Instant switches |
|---|---|---|
| Tick *Terrain blending* | 11 to 13 s | 0.8 s |
| Tick *Color correction* on Google | 11 to 13 s | 0.6 to 1.2 s |
| Tick *Color correction* on Giza | 1.1 to 1.2 s | 0.5 to 0.7 s |
| Untick *Terrain blending* | 4.5 to 4.9 s | 0.5 s |
| Any slider | 0.4 to 0.6 s | 0.6 to 0.8 s |

On a smaller view (584 Google tiles shown, 1,300 materials) the same edits took 2.6 to 5.8 s with Lighter
tiles and 0.2 to 0.4 s with Instant switches.

The sliders of both boxes are immediate either way: their numbers are custom properties of the scene
(`ogc3d_...`), which the shader groups read, so moving one touches no material.

## Tile bounds

Draws a wire outline around every visible tile, in the 3D view only: nothing is added to the scene
and nothing shows in renders. Drag *Max SSE* or move the view with it on to watch tiles split into
finer ones and coarser ones come back.

- **Off**, the default.
- **Tile objects**: each tile object's bounding box, that is what the tile actually holds. Works
  for meshes, point clouds and Gaussian splats alike; Blender's own *Bounds* display draws nothing
  for splat objects.
- **3D Tiles volumes**: the bounding volume the tileset declares for each tile: a box, a sphere
  (three circles) or a region (a box curved along the globe, as in quantized-mesh terrain). It can
  be larger than what the tile holds. cesium-native backend only.

The colour swatch sets one colour for every outline; the colour icon gives each tile its own random
colour instead. *Width* is the line width in pixels. The eye icon hides the parts of outlines that
are behind mesh and point tiles; off, every outline is drawn on top. Gaussian splats hide no
outline: they are blended without writing depth.

## Cache

In the add-on preferences: **Disk cache** and its bin under *Cache, local tilesets, library*, and in
*Performance*:

- **cesium-native cache MB**: memory for tiles that are loaded but no longer shown, so that coming
  back to a view is instant. It is not a ceiling on what is shown: tiles in view are never dropped.
  It is memory of the computer (RAM), not of the graphics card. cesium-native counts the decoded textures
  in it, about 0.6 MB per Google tile, so the default of 512 MB holds about 900 of them: one view over a
  city. A full cache is normal: it is how the cache works, not a fault. Once it is at its limit, the tiles
  seen least recently are unloaded first as others leave the view, and the preferences say so under the
  cache size (*At its limit: …*, with how many in the last 10 seconds). A bigger cache keeps those tiles,
  so orbiting a place stops loading them again; it also means more of Blender's memory (about 1 GB more at 1,024 MB) and slower updates while
  streaming (a third to a half longer, measured). See [Performance](/dev/performance#round-9).
- With the pure Python backend: *Max Tiles / tileset* (Performance). *Foveation cone*, *Edge SSE relax*,
  *Detail falloff* and *Max distance* choose what is selected, so they stay in the scene: LOD / Streaming's
  folded *Pure Python Backend* section.
