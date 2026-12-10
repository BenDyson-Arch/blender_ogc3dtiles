---
title: "The sidebar"
description: "Every panel of the 3D Tiles tab, top to bottom"
---

Each section is a panel of its own: boxed, collapsible, and re-orderable with the drag handle in its
header. Blender remembers the order and which ones are folded. In a new file, only Scene (its sections
folded) and 3D Tiles are open; every other panel and section starts
folded.

![The sidebar in three columns, as it opens: Google Photorealistic 3D Tiles over an IGN LiDAR HD tile, every box of the entry unticked and folded](/img/sidebar.jpg)

Everything open and in use: clipping by a box, an OpenStreetMap overlay, color correction and terrain blending on
the Google entry, every Nodes section ticked (back faces coloured, the IGN LiDAR classification as the metadata
colour, with its legend), and the Statistics table.

![The whole sidebar unfolded, in five columns](/img/sidebar_expanded.jpg)

| Panel | What is in it |
|---|---|
| **Scene** | First, what acts on every tileset: **Start** / **Stop**, with **Freeze** (snowflake) and **Clear All Tiles** (bin) on the same row; a tick error, the result of a copy, the online and cesium-native warnings, or, when no tileset streams, why (a tileset that did not load: *Did not load: HTTP 404 (not found, check the address)*) show above them. Then **Origin**, a dropdown with where the Blender origin comes from: Scene Georeference (when the scene has one set by another tool), First Tileset, Place, Dataset or Coordinates. **Reset Origin** is the button beside it. Under it, always, the chosen source's fields (a place is searched with Enter). Then the folded *Coordinates* (the origin and the 3D cursor in latitude, longitude and height, the cursor in ECEF, the axes), the folded *Origin Options* (**Origin at 3D Cursor**, **Origin to Sun Position**) and the folded *Globe Navigation (beta)*. |
| **3D Tiles** | The tileset list with + / − and the library button (each entry with its own counts, *visible/loaded/queued*; *Copy 3D Tiles Setup* and *Paste 3D Tiles Setup* are in Blender's Edit menu), then the selected tileset's Type, address and *Match Height to Terrain*, and the folds **Overrides** (its own *Tileset Max SSE* and, for an ion or Google entry, its *Token Override*; the header counts those in use, *Overrides (1)*), *Clipping*, *Markers* (a tileset of tilesets) and *Terrain Blending (beta)*. A fold with a checkbox in its header is something to switch on; a click on its name folds it. Under a line, *All tilesets*: three folds for every tileset at once, shown even with no tileset. **Geometry**: shared geometry nodes, demo graphs, relation lines, and a folded *Point Clouds* section (point display, radius, adaptive size). **Shading**: shared shader nodes, the looks (Lit, Shadeless, X-ray), back-face handling, a button that opens a tile's own material. **Metadata**: read feature metadata, colour tiles by a property, elevation, tile or tileset, voxel display. |
| **Raster Overlays** | Built like 3D Tiles, for the tileset selected there (shown once one is): *Drape on* followed by the tileset's name switches its overlays on, then *Opacity (all)* and *Raster detail px*, the overlay list with + / − and the library button, the selected overlay's settings, and the *Color Correction* fold, which grades the whole tileset. |
| **Render** | Stream for the viewport or the scene camera, converged animation, and a folded *Compositing* section: beauty compositor nodes with their sliders, the atmosphere preset. |
| **LOD / Streaming** | *Max SSE (live)* first, the only Max SSE of the sidebar, then *Stream for*, tile bounds, a folded *Pure Python Backend* section (with that backend only), and a folded *Statistics* section: a table with a row per tileset, the total first, in two blocks: the tiles shown (eye), loaded (tick) and queued (hourglass); then, under a double rule, the vertices (points included), triangles, textures and their megapixels (Mpx) of the tiles shown (counted only while it is open, once a second, from the tiles' own meshes, so discs, splats and scattered objects are not in it; an overlay image shared by many tiles counts once). **Performance and Cache…** opens the add-on preferences, where the settings of the computer are. |

The backend (cesium-native or pure Python) is chosen in the add-on preferences, in the folded *Developer*
section.

## LOD / Streaming and the preferences

Defaults: Max SSE 16 px, 20 concurrent requests, 4 imports per tick.

What depends on the computer rather than on the scene is in the add-on preferences, the same for every
file: *Preferences > Add-ons > OGC 3D Tiles > Performance* holds Concurrent Requests, cesium-native cache
MB, Imports / tick, Build ms while navigating, Gather tiles for ms, Longer steps while idle, **Max points /
vertices (M, beta)**, Tile materials, Tile materials from a template, Decoded textures and, for the pure
Python backend, Max Tiles / tileset; *Cache, local tilesets, library* holds Disk cache and its bin. The
scene keeps Max SSE, Stream for, the tile bounds and the pure Python backend's foveation, detail falloff
and max distance, which choose what is shown. See [LOD / Streaming](/features/lod-streaming).

**Max points / vertices (M, beta)** caps what is shown, all tilesets together. Over the cap every
tileset is streamed coarser (its SSE is multiplied, and LOD / Streaming shows by how much) until the view
fits; detail returns when there is room. 0, the default, means no cap. The coarsest tiles of a tileset
are always shown, so a cap below their size cannot be met.

## The four node rows

*Shared shader nodes*, *Shared geometry nodes*, *Beauty compositor nodes* and *Color tiles by* work the
same way:

- the checkbox creates the node group when missing and puts it on every tile, loaded or streamed
  later. Unticking takes it off and keeps the group in the file, so hand edits survive;
- the node button opens the group pinned in a node editor (an existing one, or the 3D viewport split
  in two);
- the arrow menu resets the group to the add-on's default nodes, or deletes it.

The other node groups have the same node button next to their setting: the point display, splat
tiles, the voxel display, a tileset's clipping volumes and the viewport-region clip.
